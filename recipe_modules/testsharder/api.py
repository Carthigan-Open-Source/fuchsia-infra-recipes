# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe module that wraps the testsharder tool, which searches a Fuchsia build for
test specifications and groups them into shards.

The tool assigns a unique name to each produced shard.

Testsharder tool:
https://fuchsia.googlesource.com/fuchsia/+/refs/heads/main/tools/integration/testsharder/cmd/
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, cast

from recipe_engine import config_types, recipe_api, recipe_test_api

if TYPE_CHECKING:
    from . import DEPS, TEST_API


TESTSHARDER_STATS_PROPERTY = "testsharder_stats"


@dataclasses.dataclass(frozen=True)
class Shard:
    """Represents an immutable shard of several tests with one common environment."""

    # The name of the shard.
    name: str

    # Whether this shard can be skipped. If this shard has tests that should be
    # run, this will be false.
    skippable: bool

    # The device type (or os for host tests) and target CPU architecture.
    env_name: str

    # A sequence of dicts representing tests.
    tests: list[dict]

    # A dictionary of Swarming dimensions, mapping name to value.
    dimensions: dict[str, str]

    # The host CPU for this shard.
    host_cpu: str

    # The execution timeout to set for the task that runs this shard.
    timeout_secs: int = 0

    # A service account to be attached to a swarming task when this shard is run.
    service_account: str = ""

    # The runtime dependencies of the tests in the shard given as relative paths
    # within the build directory. This field only makes sense for Linux and Mac
    # tests.
    deps: list[str] = dataclasses.field(default_factory=list)

    # Whether the test is expected to run against a product bundle that supports
    # SSH.
    expects_ssh: bool = False

    # Whether the test is a boot test.
    is_boot_test: bool = False

    # Whether this shard contains only tests that produce performance results.
    # Test failures in these shards are retried by re-running the whole shard.
    is_perf: bool = False

    # A summary containing the test results of this shard.
    summary_if_skipped: dict = dataclasses.field(default_factory=dict)

    # The CIPD packages to install on the Swarming task that runs this shard.
    cipd_packages: list[dict[str, str]] = dataclasses.field(default_factory=list)

    # The swarming bot dimensions to use for this shard.
    bot_dimensions: dict[str, str] = dataclasses.field(default_factory=dict)

    # The experiments from the testsharder_params.
    experiment_specs: list[str] = dataclasses.field(default_factory=list)

    # The actual experiments enabled for this shard. The same set
    # of experiments should be enabled for every shard in a single build.
    enabled_experiments: list[str] = dataclasses.field(default_factory=list)

    # The base swarming command.
    base_command: list[str] = dataclasses.field(default_factory=list)

    # The relative cwd to use for the swarming task.
    relative_cwd: str = ""

    # The test manifest containing all the tests to run.
    tests_json: str = ""

    # The botanist config.
    botanist_config: str = ""

    # The env_prefixes to set on the task request for this shard.
    env_prefixes: dict[str, str] = dataclasses.field(default_factory=dict)

    # The fint set artifacts metadata attached to the shard when running with
    # local build artifacts.
    build_metadata: dict[str, str] = dataclasses.field(default_factory=dict)

    @classmethod
    def from_jsonish(cls, jsond: Mapping[str, Any]) -> Shard:
        """Creates a new Shard from a JSON-compatible Python dict."""

        return cls(
            name=jsond["name"],
            skippable=jsond["skippable"],
            env_name=jsond["env_name"],
            tests=jsond["tests"],
            dimensions=jsond["environment"]["dimensions"],
            host_cpu=jsond["host_cpu"],
            service_account=jsond["environment"].get("service_account", ""),
            deps=jsond.get("deps", ()),
            timeout_secs=jsond.get("timeout_secs", 0),
            expects_ssh=jsond.get("expects_ssh", False),
            is_boot_test=jsond.get("is_boot_test", False),
            is_perf=jsond.get("is_perf", False),
            summary_if_skipped=jsond.get("summary_if_skipped", {}),
            cipd_packages=jsond.get("cipd_packages", ()),
            bot_dimensions=jsond.get("bot_dimensions", {}),
            experiment_specs=jsond.get("experiment_specs", ()),
            enabled_experiments=jsond.get("enabled_experiments", ()),
            base_command=jsond.get("base_command", ()),
            relative_cwd=jsond.get("relative_cwd", ""),
            tests_json=jsond.get("tests_json", ""),
            botanist_config=jsond.get("botanist_config", ""),
            env_prefixes=jsond.get("env_prefixes", {}),
            build_metadata=jsond.get("build_metadata", {}),
        )

    def to_jsonish(self) -> dict[str, Any]:
        """Generates a JSON-compatible dictionary from this Shard."""
        result = dataclasses.asdict(self)
        result["environment"] = {
            "dimensions": self.dimensions,
            "service_account": self.service_account,
        }
        result.pop("dimensions", None)
        result.pop("service_account", None)
        return result

    @property
    def os(self) -> str | None:
        """Returns the OS that the shard's tests should run on."""
        return self.dimensions.get("os")

    @property
    def device_type(self) -> str | None:
        """Returns the device type used by the shard."""
        return self.dimensions.get("device_type")

    @property
    def targets_fuchsia(self) -> bool:
        """Returns whether the shard of tests is meant to run on or against fuchsia."""
        return self.os not in ["Linux", "Mac"]

    @property
    def should_skip(self) -> bool:
        """Returns true if this shard is determined to be skippable by testsharder."""
        return self.skippable


@dataclasses.dataclass(frozen=True)
class TestModifier:
    name: str
    os: str = ""
    total_runs: int = 0
    affected: bool = False
    max_attempts: int = 1
    max_matches: int = 50

    def render_to_jsonish(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    def merge(self, mod: TestModifier) -> TestModifier:
        """Returns a new TestModifier with merged fields from mod and self.

        Except for `total_runs`, the same field cannot be set to different
        non-default values for both modifiers. For `total_runs`, we pick the
        larger value.
        """
        fields = {}
        for field in dataclasses.fields(self):
            v1 = getattr(self, field.name)
            v2 = getattr(mod, field.name)
            if field.name in ["total_runs", "max_attempts"]:
                # A total_runs of 0 means to run as many times as will fit in one
                # shard whereas a negative total_runs value means to not multiply it
                # at all. Thus, we should take the value of 0 over a negative value.
                fields[field.name] = max(v1, v2)
                continue
            assert not (v1 and v2 and v1 != v2), (
                "multiple modifiers have conflicting values for the same test"
            )
            fields[field.name] = v1 or v2
        return type(self)(**fields)


class TestsharderApi(recipe_api.RecipeApi):
    """Module for interacting with the Testsharder tool.

    The testsharder tool accepts a set of test specifications and
    produces a file containing shards of execution.
    """

    m: DEPS
    test_api: TEST_API

    Shard = Shard
    TestModifier = TestModifier
    TESTSHARDER_STATS_PROPERTY = TESTSHARDER_STATS_PROPERTY

    def execute(
        self,
        step_name: str,
        testsharder_path: config_types.Path | str,
        build_dir: config_types.Path,
        checkout_dir: config_types.Path,
        params_file: config_types.Path,
        modifiers: Iterable[TestModifier] | None = None,
        output_file: config_types.Path | None = None,
        use_affected_tests: bool = False,
        affected_tests: Iterable[str] | None = None,
        affected_tests_max_attempts: int = 0,
        affected_only: bool = False,
        skip_unaffected_tests: bool = False,
        test_on_gce: bool = False,
        random_order_in_shards_seed: int | None = None,
        random_shard_partitioning_seed: int | None = None,
        report_stats: bool = True,
    ) -> list[Shard]:
        """Executes the testsharder tool.

        Filter out tests that run on GCE if test_on_gce is False.
        The test_on_gce argument is based on the test_on_gce field in the test spec.

        Args:
          step_name (str): name of the step.
          testsharder_path (Path): path to the testsharder tool.
          build_dir (Path): path to a Fuchsia build directory root, in
            which GN has been run (ninja need not have been executed).
          checkout_dir (Path): path to a Fuchsia checkout directory root.
          params_file (Path): path to a textproto which contains parameters to
            pass to testsharder.
          modifiers (list(TestModifier)): the test modifiers specifying
            tests to run multiple times or to label as affected tests; if
            supplied, new shards will be created to run them.
          output_file (Path): optional file path to leak output to.
          use_affected_tests (bool): whether or not to pass affected tests flags to testsharder.
          affected_tests (list(str)): names of affected tests.
          affected_tests_max_attempts (int): max attempts for affected tests which are
            not multiplied.
          affected_only (bool): whether to only create shards for affected tests.
          skip_unaffected_tests (bool): whether to skip running unaffected tests.
          test_on_gce (bool): whether to include tests that run on GCE.
          random_order_in_shards_seed (int): optional random seed to pass to
            testsharder for randomizing the test order within shards.
          random_shard_partitioning_seed (int): optional random seed to pass to
            testsharder for randomizing the partitioning of tests into shards.
          report_stats (bool): whether to report the shard stats JSON dict from
            -stats-output-file as the testsharder_stats build property.

        Returns:
          A list of Shards, each representing one test shard.
        """
        self.m.file.read_text(
            "read testsharder params",
            params_file,
            test_data='field: "value"',
        )
        logs = {}
        cmd = [
            testsharder_path,
            "-build-dir",
            build_dir,
            "-checkout-dir",
            checkout_dir,
            "-output-file",
            self.m.json.output(leak_to=output_file),
            "-params-file",
            params_file,
            "-stats-output-file",
            self.m.json.output(name="testsharder_stats"),
        ]
        if modifiers:
            input_json = [
                m.render_to_jsonish() for m in self._combine_modifiers(modifiers)
            ]
            cmd += ["-modifiers", self.m.json.input(input_json)]
            logs["test_modifiers.json"] = self.m.json.dumps(input_json, indent=2)

        if use_affected_tests:
            assert affected_tests is not None
            affected_tests_text = "\n".join(affected_tests) + "\n"
            cmd += [
                "-affected-tests",
                self.m.raw_io.input(affected_tests_text),
                "-affected-tests-max-attempts",
                affected_tests_max_attempts,
            ]
            logs["affected_tests.txt"] = affected_tests_text
        if affected_only:
            cmd.append("-affected-only")
        if skip_unaffected_tests:
            cmd.append("-skip-unaffected")
        # These seed values may be 0, telling testsharder to use its original
        # ordering/partitioning. We pass the value explicitly in that case for
        # debuggability and clarity.
        if random_order_in_shards_seed is not None:
            cmd.extend(["-random-order-in-shards-seed", random_order_in_shards_seed])
        if random_shard_partitioning_seed is not None:
            cmd.extend(
                ["-random-shard-partitioning-seed", random_shard_partitioning_seed]
            )

        step = self.m.step(
            step_name,
            cmd,
            stderr=self.m.raw_io.output_text(add_output_log=True),
            ok_ret="any",
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.json.test_api
            ).output({"longest_shard_duration_secs": 100}, name="testsharder_stats"),
        )
        step.presentation.logs.update(logs)
        assert step.retcode is not None
        if step.retcode > 0:
            step.presentation.status = self.m.step.FAILURE
            if not step.stderr.strip():  # pragma: no cover
                # In the unlikely event that there are no logs to explain the
                # failure, emit a regular step failure error message.
                self.m.step.raise_on_failure(step)
            raise self.m.step.StepFailure(
                "testsharder failed:\n\n%s"
                % (
                    self.m.buildbucket_util.summary_message(
                        step.stderr,
                        truncation_message="(truncated, see %s stderr for details)"
                        % step_name,
                    )
                )
            )

        shards = []
        for s in step.json.output:
            shard = Shard.from_jsonish(s)
            if not shard.tests:
                raise self.m.step.StepFailure(f"shard {shard.name} has no tests to run")
            # TODO(b/422604948): Consider moving this logic to the golang testsharder source code.
            if not test_on_gce and shard.device_type == "GCE":
                continue
            shards.append(shard)
        if report_stats:
            step.presentation.properties[TESTSHARDER_STATS_PROPERTY] = (
                step.json.outputs["testsharder_stats"]
            )
        return shards

    def _combine_modifiers(
        self, modifiers: Iterable[TestModifier]
    ) -> list[TestModifier]:
        """Combine modifiers so there is one per test name."""
        mod_map = {}
        for m in modifiers:
            if m.name in mod_map:
                mod_map[m.name] = mod_map[m.name].merge(m)
            else:
                mod_map[m.name] = m
        return sorted(mod_map.values(), key=lambda m: m.name)

    def affected_test_modifiers(
        self, tests: Iterable[str], max_attempts: int
    ) -> list[TestModifier]:
        """Returns TestModifiers for the given tests with the affected property set.

        The total_runs should be set to a negative number so that the test
        doesn't get counted as a multiplier.
        """
        return [
            TestModifier(
                name=test, total_runs=-1, affected=True, max_attempts=max_attempts
            )
            for test in tests
        ]

    def should_run_all_tests(self, commit_message: str) -> bool:
        """Extracts the value of the "Run-All-Tests" footer.

        Args:
          commit_message (str): The commit message in which to search for the footer.

        Returns:
          True if we Run-All-Tests is set, False if not.
        """
        run_all_tests_re = r"(?i)run-all-tests:\s*(true|false)"
        match = re.search(run_all_tests_re, commit_message, re.MULTILINE)
        if match and match.group(1).lower() == "true":
            return True
        return False

    def extract_multipliers(self, commit_message: str) -> list[TestModifier]:
        """Extracts the value of the "Multiply/MULTIPLY" footer.

        Syntax:
            Multiply: testsharder_tests (linux): 123, foo_tests (fuchsia): 5

        Args:
            commit_message (str): The commit message in which to search for the footer.

        Returns:
            A list of `TestModifier`, which will be empty if the commit message
            doesn't contain the footer.
        """
        multipliers = []

        prefix = r"^\s*(MULTIPLY|Multiply)\s*[:=]\s*"

        multiplier_regex = re.compile(
            r"""
        # Required name. It cannot contain commas, spaces, or parentheses. The
        # question mark makes it non-greedy to prevent the colon preceding the
        # optional run count from being considered part of the name.
        (?P<name>[^,\(\s]+?)
        \s*
        # Optional "os" in parentheses
        (
            \(
            \s*
            (?P<os>\w*)
            \s*
            \)
        )?
        \s*
        # Optional "total_runs" integer, preceded by a colon and any number of
        # spaces.
        (
            :\s*
            (?P<total_runs>\d+)
        )?
        """,
            re.VERBOSE,
        )

        for line in commit_message.splitlines():
            line = line.strip()
            footer_match = re.match(prefix, line)
            if not footer_match:
                continue

            raw_multipliers = line[footer_match.end() :].strip(" ,").split(",")
            for raw_multiplier in raw_multipliers:
                raw_multiplier = raw_multiplier.strip()
                match = multiplier_regex.fullmatch(raw_multiplier)
                if not match:
                    raise self.m.step.StepFailure(
                        f"invalid multiplier {raw_multiplier!r}"
                    )
                multipliers.append(
                    TestModifier(
                        name=match.group("name"),
                        os=match.group("os") or "",
                        total_runs=int(match.group("total_runs") or 0),
                    )
                )

        return multipliers
