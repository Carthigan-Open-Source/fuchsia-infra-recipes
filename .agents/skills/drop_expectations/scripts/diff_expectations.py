#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Differential Step Matrix Analyzer for LUCI Recipe Expectation JSONs.

Extracts behavioral invariants, differential steps, output properties,
and CLI variations across recipe test expectations to guide assertion-style
test migration.
"""

from __future__ import annotations

import argparse
import glob
import json
import signal
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

# Gracefully handle piping to tools like head, less, grep
try:
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
except (AttributeError, ValueError):
    pass


def load_expectations(target_path: Path) -> dict[str, list[dict[str, Any]]]:
    """Loads JSON files and prunes extraneous metadata."""
    files: list[Path] = []
    path_str = str(target_path)
    if any(c in path_str for c in ("*", "?", "[")):
        files = sorted(Path(p) for p in glob.glob(path_str))
    elif target_path.is_dir():
        files = sorted(target_path.glob("*.json"))
    elif target_path.is_file():
        files = [target_path]
    else:
        files = sorted(Path(p) for p in glob.glob(path_str))

    data: dict[str, list[dict[str, Any]]] = {}
    for f in files:
        test_name = f.stem
        try:
            with open(f, encoding="utf-8") as fp:
                raw_steps = json.load(fp)
                pruned_steps: list[dict[str, Any]] = []
                for s in raw_steps:
                    step: dict[str, Any] = {}
                    if "name" in s:
                        step["name"] = s["name"]
                    if "cmd" in s:
                        step["cmd"] = s["cmd"]
                    if "env" in s:
                        step["env"] = s["env"]

                    # Extract output properties from annotations
                    props: dict[str, Any] = {}
                    for line in s.get("~followup_annotations", []):
                        if line.startswith("@@@SET_BUILD_PROPERTY@"):
                            raw = line[len("@@@SET_BUILD_PROPERTY@") :]
                            if raw.endswith("@@@"):
                                raw = raw[:-3]
                            if "@" in raw:
                                k, v = raw.split("@", 1)
                                try:
                                    props[k] = json.loads(v)
                                except Exception:
                                    props[k] = v
                    if props:
                        step["output_properties"] = props

                    pruned_steps.append(step)
                data[test_name] = pruned_steps
        except Exception as e:
            print(f"Error reading {f}: {e}", file=sys.stderr)
    return data


def compute_step_matrix(
    data: dict[str, list[dict[str, Any]]],
) -> tuple[
    dict[str, set[str]],
    dict[str, list[str]],
    dict[str, dict[str, list[str]]],
    dict[str, dict[str, dict[str, Any]]],
    dict[str, dict[str, dict[str, Any]]],
]:
    """Computes basic mapping structures across all tests."""
    step_to_tests: dict[str, set[str]] = defaultdict(set)
    test_to_steps: dict[str, list[str]] = defaultdict(list)
    step_cmds: dict[str, dict[str, list[str]]] = defaultdict(dict)
    step_envs: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    step_props: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)

    for test_name, steps in data.items():
        for step in steps:
            name = step.get("name")
            if not name:
                continue
            step_to_tests[name].add(test_name)
            test_to_steps[test_name].append(name)
            cmd = step.get("cmd")
            if cmd:
                step_cmds[name][test_name] = [str(x) for x in cmd]
            env = step.get("env")
            if env:
                step_envs[name][test_name] = env
            props = step.get("output_properties")
            if props:
                step_props[name][test_name] = props

    return step_to_tests, test_to_steps, step_cmds, step_envs, step_props


def analyze_suite(
    data: dict[str, list[dict[str, Any]]], top_level_only: bool = False
) -> None:
    """Computes differential step matrix across all tests."""
    total_tests = len(data)
    if total_tests == 0:
        print("No expectation JSON files found.")
        return

    step_to_tests, _, step_cmds, step_envs, step_props = compute_step_matrix(data)

    if top_level_only:
        step_to_tests = {s: tests for s, tests in step_to_tests.items() if "." not in s}

    common_steps = [
        s for s, tests in step_to_tests.items() if len(tests) == total_tests
    ]
    diff_steps = [s for s, tests in step_to_tests.items() if len(tests) < total_tests]

    print(f"=== Suite Analysis: {total_tests} tests ===\n")
    print(f"Total Unique Steps: {len(step_to_tests)}")
    print(f"Common Invariants (Run in ALL tests): {len(common_steps)}")
    print(f"Differential Steps (Run in SOME tests): {len(diff_steps)}\n")

    if common_steps:
        print("=" * 60)
        print("COMMON INVARIANTS (Candidate MustRun milestones)")
        print("=" * 60)
        top_invariants = [s for s in common_steps if "." not in s]
        nested_invariants = [s for s in common_steps if "." in s]
        if top_invariants:
            print("Top-level steps:")
            for s in top_invariants:
                print(f"  - {s}")
        if nested_invariants and not top_level_only:
            print(f"\nNested sub-steps ({len(nested_invariants)} total):")
            for s in nested_invariants[:10]:
                print(f"  - {s}")
            if len(nested_invariants) > 10:
                print(f"  ... (+{len(nested_invariants) - 10} more)")
        print()

    if diff_steps:
        print("=" * 60)
        print("DIFFERENTIAL STEPS (Candidate MustRun / DoesNotRun)")
        print("=" * 60)
        sorted_diff = sorted(diff_steps, key=lambda s: (len(step_to_tests[s]), s))
        for s in sorted_diff:
            present_in = sorted(step_to_tests[s])
            absent_in = sorted(set(data.keys()) - step_to_tests[s])
            tag = "[top]" if "." not in s else "     "
            print(f"\n{tag} Step: '{s}'")
            print(f"  [+] Runs in ({len(present_in)}): {', '.join(present_in)}")
            if len(absent_in) <= 5:
                print(
                    f"  [-] Does NOT run in ({len(absent_in)}): {', '.join(absent_in)}"
                )
            else:
                summary_absent = ", ".join(absent_in[:5])
                extra = len(absent_in) - 5
                print(
                    f"  [-] Does NOT run in ({len(absent_in)}): "
                    f"{summary_absent} ... (+{extra} more)"
                )
        print()

    # CLI variations on shared steps
    differing_cmds = {}
    for s, test_cmd_map in step_cmds.items():
        if top_level_only and "." in s:
            continue
        if len(test_cmd_map) < 2:
            continue
        cmds_str = {t: " ".join(cmd) for t, cmd in test_cmd_map.items()}
        if len(set(cmds_str.values())) > 1:
            differing_cmds[s] = cmds_str

    if differing_cmds:
        print("=" * 60)
        print("COMMAND-LINE DIFFERENCES IN SHARED STEPS")
        print("=" * 60)
        for s, cmds_str in sorted(differing_cmds.items()):
            print(f"\nStep with varying CLI: '{s}'")
            cmd_groups: dict[str, list[str]] = defaultdict(list)
            for t, cmd_s in cmds_str.items():
                cmd_groups[cmd_s].append(t)
            for cmd_s, tests in cmd_groups.items():
                preview = cmd_s[:120] + "..." if len(cmd_s) > 120 else cmd_s
                print(f"  Tests [{', '.join(tests)}]:\n    {preview}")
        print()

    # Output property differences on shared steps
    differing_props = {}
    for s, test_prop_map in step_props.items():
        if top_level_only and "." in s:
            continue
        props_str = {t: json.dumps(p, sort_keys=True) for t, p in test_prop_map.items()}
        if len(set(props_str.values())) > 1 or len(test_prop_map) < total_tests:
            differing_props[s] = props_str

    if differing_props:
        print("=" * 60)
        print("OUTPUT PROPERTY DIFFERENCES IN STEPS")
        print("=" * 60)
        for s, props_str in sorted(differing_props.items()):
            print(f"\nStep setting properties: '{s}'")
            prop_groups: dict[str, list[str]] = defaultdict(list)
            for t, p_s in props_str.items():
                prop_groups[p_s].append(t)
            for p_s, tests in prop_groups.items():
                preview = p_s[:120] + "..." if len(p_s) > 120 else p_s
                print(f"  Tests [{', '.join(tests)}]:\n    {preview}")
        print()

    # Environment variations on shared steps
    differing_envs = {}
    for s, test_env_map in step_envs.items():
        if top_level_only and "." in s:
            continue
        if len(test_env_map) < 2:
            continue
        envs_str = {
            t: json.dumps(env, sort_keys=True) for t, env in test_env_map.items()
        }
        if len(set(envs_str.values())) > 1:
            differing_envs[s] = envs_str

    if differing_envs:
        print("=" * 60)
        print("ENVIRONMENT DIFFERENCES IN SHARED STEPS")
        print("=" * 60)
        for s, envs_str in sorted(differing_envs.items()):
            print(f"\nStep with varying ENV: '{s}'")
            env_groups: dict[str, list[str]] = defaultdict(list)
            for t, env_s in envs_str.items():
                env_groups[env_s].append(t)
            for env_s, tests in env_groups.items():
                preview = env_s[:120] + "..." if len(env_s) > 120 else env_s
                print(f"  Tests [{', '.join(tests)}]:\n    {preview}")
        print()


def analyze_test(
    data: dict[str, list[dict[str, Any]]],
    test_name: str,
    top_level_only: bool = False,
) -> None:
    """Analyzes a single test's differential profile against the suite."""
    if test_name not in data:
        print(f"Error: Test '{test_name}' not found.", file=sys.stderr)
        return

    step_to_tests, test_to_steps, step_cmds, _, step_props = compute_step_matrix(data)
    total_tests = len(data)

    if top_level_only:
        step_to_tests = {s: tests for s, tests in step_to_tests.items() if "." not in s}

    my_steps = [s for s in test_to_steps[test_name] if s in step_to_tests]
    my_steps_set = set(my_steps)

    # 1. Unique steps (only run in this test)
    unique_steps = [s for s in my_steps if len(step_to_tests[s]) == 1]

    # 2. Shared differential steps (run in this test + some others, but not all)
    shared_diff_run = [s for s in my_steps if 1 < len(step_to_tests[s]) < total_tests]

    # 3. Differential steps skipped by this test
    diff_skipped = [
        s
        for s, tests in step_to_tests.items()
        if s not in my_steps_set and len(tests) < total_tests
    ]

    print(f"=== Differential Profile: '{test_name}' ===\n")

    print("=" * 60)
    print("UNIQUE STEPS (Only this test runs them -> Strong MustRun candidate)")
    print("=" * 60)
    if unique_steps:
        for s in unique_steps:
            tag = "[top]" if "." not in s else "     "
            print(f"  {tag} {s}")
    else:
        print("  (None)")
    print()

    print("=" * 60)
    print("SHARED DIFFERENTIAL STEPS RUN")
    print("=" * 60)
    if shared_diff_run:
        for s in shared_diff_run:
            other_tests = sorted(step_to_tests[s] - {test_name})
            tag = "[top]" if "." not in s else "     "
            print(f"  {tag} {s}")
            print(f"      Also runs in: {', '.join(other_tests)}")
    else:
        print("  (None)")
    print()

    print("=" * 60)
    print("DIFFERENTIAL STEPS SKIPPED (Strong DoesNotRun candidate)")
    print("=" * 60)
    if diff_skipped:
        diff_skipped.sort(key=lambda s: len(step_to_tests[s]), reverse=True)
        for s in diff_skipped:
            runs_in = sorted(step_to_tests[s])
            tag = "[top]" if "." not in s else "     "
            print(f"  {tag} {s}")
            print(f"      Runs in ({len(runs_in)}): {', '.join(runs_in)}")
    else:
        print("  (None)")
    print()

    # CLI flag differences for this test compared to majority command
    print("=" * 60)
    print("COMMAND-LINE VARIATIONS IN THIS TEST")
    print("=" * 60)
    cli_diff_found = False
    for s in my_steps:
        if s not in step_cmds or len(step_cmds[s]) < 2:
            continue
        my_cmd = step_cmds[s][test_name]
        all_cmds = [tuple(c) for c in step_cmds[s].values()]
        # Compare against the most common command across the suite
        majority_cmd, _ = Counter(all_cmds).most_common(1)[0]
        if tuple(my_cmd) != majority_cmd:
            cli_diff_found = True
            added = [arg for arg in my_cmd if arg not in majority_cmd]
            removed = [arg for arg in majority_cmd if arg not in my_cmd]
            print(f"Step: '{s}' (diff against majority)")
            if added:
                print(f"  Args added: {added}")
            if removed:
                print(f"  Args removed: {removed}")
    if not cli_diff_found:
        print("  (No distinct CLI flag variations detected for this test)")
    print()

    # Output properties set in this test
    print("=" * 60)
    print("OUTPUT PROPERTIES IN THIS TEST")
    print("=" * 60)
    props_found = False
    for s in my_steps:
        if s in step_props and test_name in step_props[s]:
            props_found = True
            my_p = step_props[s][test_name]
            print(f"Step: '{s}'")
            for k, v in sorted(my_p.items()):
                print(f"  {k}: {json.dumps(v)}")
    if not props_found:
        print("  (No output properties recorded for this test)")
    print()


def prune_expectations(data: dict[str, list[dict[str, Any]]], output_dir: Path) -> None:
    """Writes pruned JSONs containing name, cmd, env, and output_properties."""
    output_dir.mkdir(parents=True, exist_ok=True)
    for test_name, steps in data.items():
        out_file = output_dir / f"{test_name}.json"
        with open(out_file, "w", encoding="utf-8") as fp:
            json.dump(steps, fp, indent=2)
    print(f"Pruned {len(data)} test expectations saved to: {output_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Analyze LUCI recipe test expectations for diffs."
    )
    parser.add_argument(
        "target",
        type=Path,
        help="Path to .expected directory or glob pattern matching JSONs.",
    )
    parser.add_argument(
        "--test",
        type=str,
        default=None,
        help="Analyze differential profile for a specific test name.",
    )
    parser.add_argument(
        "--top-level",
        action="store_true",
        help="Restrict step analysis to top-level steps (no dots).",
    )
    parser.add_argument(
        "--prune-to",
        type=Path,
        default=None,
        help="Save pruned JSON expectations to target directory.",
    )
    args = parser.parse_args()

    data = load_expectations(args.target)
    if args.prune_to:
        prune_expectations(data, args.prune_to)
    elif args.test:
        analyze_test(data, args.test, top_level_only=args.top_level)
    else:
        analyze_suite(data, top_level_only=args.top_level)


if __name__ == "__main__":
    main()
