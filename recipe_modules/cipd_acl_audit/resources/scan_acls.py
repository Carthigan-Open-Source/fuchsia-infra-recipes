#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Collects CIPD ACL grants for a set of top-level prefixes.

CIPD has no batch metadata RPC -- `cipd acl-list` takes one path -- so auditing
the Fuchsia prefixes needs a few thousand calls, far too many to run as
individual recipe steps. This runs them one at a time inside a single step.

Calls are deliberately serial and spaced out: CIPD has no request quota to
protect it, so this stays well below a rate that would be noticeable. This is a
periodic audit on a cheap VM, so a run measured in minutes costs nothing.

`acl-list` returns the whole inherited chain for a path, so those calls collapse
to a couple hundred distinct grants; only those are returned. Policy evaluation
stays in the recipe module, where simulation tests cover it.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from typing import Any

ROLES = ("OWNER", "WRITER", "READER")

# Pause between CIPD requests. CIPD does not rate-limit us, so it is on us not
# to hammer it; a slow audit is free but a throttled backend is not.
REQUEST_INTERVAL_SECONDS = 0.1


def run_cipd_json(
    cipd: str,
    flags: list[str],
    target: str,
    retries: int,
) -> tuple[object | None, str]:
    """Runs a cipd subcommand with -json-output, retrying transient failures.

    cipd requires flags before the positional argument
    (`cipd ls -r -h -json-output FILE PREFIX`); putting the prefix first makes
    `ls` fail with "expecting from 0 to 1 positional arguments".
    """
    time.sleep(REQUEST_INTERVAL_SECONDS)

    error = ""
    for attempt in range(retries + 1):
        if attempt:
            # Jittered, so a blip doesn't turn into a tight retry loop.
            time.sleep(min(2 ** (attempt - 1), 8) * (0.5 + random.random()))

        handle, out_path = tempfile.mkstemp(suffix=".json")
        os.close(handle)
        try:
            proc = subprocess.run(
                [cipd, *flags, "-json-output", out_path, target],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                error = (proc.stderr or proc.stdout or "").strip()
                error = error.splitlines()[0] if error else f"exit {proc.returncode}"
                continue
            with open(out_path, encoding="utf-8") as f:
                payload = json.load(f)
        except (OSError, ValueError) as e:
            error = str(e)
            continue
        finally:
            try:
                os.remove(out_path)
            except OSError:
                pass
        return payload.get("result"), ""
    return None, error


def list_packages(
    cipd: str, prefix: str, include_hidden: bool, retries: int
) -> tuple[list[str], str]:
    """Lists everything under `prefix` recursively.

    `cipd ls -r` returns sub-directories (with a trailing slash) as well as
    packages; both can carry ACL definitions, so both are scanned.
    """
    flags = ["ls", "-r"]
    if include_hidden:
        flags.append("-h")
    result, error = run_cipd_json(cipd, flags, prefix, retries)
    if error:
        return [], error

    packages = []
    seen = set()
    for entry in result or []:
        cleaned = entry.rstrip("/")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            packages.append(cleaned)
    return packages, ""


def scan_prefix(
    cipd: str, prefix: str, include_hidden: bool, retries: int
) -> dict[str, Any]:
    """Collects every distinct ACL grant visible under a single prefix."""
    errors = []
    packages, error = list_packages(cipd, prefix, include_hidden, retries)
    if error:
        errors.append(f"ls {prefix}: {error}")

    # The prefix itself holds the top-level grants and is not in its own listing.
    targets = [prefix] + packages

    # package_path -> role -> principal -> modified_by.
    grants: dict[str, dict[str, dict[str, str]]] = {}

    for target in targets:
        acls, error = run_cipd_json(cipd, ["acl-list"], target, retries)
        if error:
            errors.append(f"acl-list {target}: {error}")
            continue
        for role in ROLES:
            for entry in (acls or {}).get(role) or []:
                path = entry.get("package_path", "")
                modified_by = entry.get("modified_by", "")
                for principal in entry.get("principals") or []:
                    grants.setdefault(path, {}).setdefault(role, {}).setdefault(
                        principal, modified_by
                    )

    flattened = []
    for path in sorted(grants):
        for role in ROLES:
            for principal in sorted(grants[path].get(role, {})):
                flattened.append(
                    {
                        "package_path": path,
                        "role": role,
                        "principal": principal,
                        "modified_by": grants[path][role][principal],
                    }
                )

    return {
        "package_count": len(packages),
        "scanned_count": len(targets),
        "grants": flattened,
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan CIPD ACLs for a set of prefixes."
    )
    parser.add_argument("--input", required=True, help="Path to JSON input file.")
    parser.add_argument("--output", required=True, help="Path to JSON output file.")
    args = parser.parse_args()

    with open(args.input, encoding="utf-8") as f:
        config = json.load(f)

    cipd = config["cipd"]
    include_hidden = config.get("include_hidden", True)
    retries = config.get("retries", 3)

    results = {}
    for prefix in config["prefixes"]:
        start = time.time()
        results[prefix] = scan_prefix(cipd, prefix, include_hidden, retries)
        print(
            f"{prefix}: {results[prefix]['package_count']} packages, "
            f"{len(results[prefix]['grants'])} distinct grants, "
            f"{len(results[prefix]['errors'])} errors "
            f"in {time.time() - start:.1f}s",
            flush=True,
        )
        for error in results[prefix]["errors"]:
            print(f"  {error}", file=sys.stderr, flush=True)

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump({"prefixes": results}, f)

    # Failures are reported in the payload; exiting non-zero would turn a
    # network blip into an infra failure.
    return 0


if __name__ == "__main__":
    sys.exit(main())
