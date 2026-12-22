# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import dataclasses
import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from recipe_engine import recipe_api, recipe_test_api, step_data
from recipe_engine.config_types import Path

from PB.go.chromium.org.luci.resultdb.proto.v1 import common as resultdb_common_pb2
from PB.recipe_modules.fuchsia.testing.properties import (
    ExonerationMode,
    InputProperties,
)

from RECIPE_MODULES.fuchsia.build.orchestration_inputs import TestOrchestrationInputs
from RECIPE_MODULES.fuchsia.swarming_retry import api as swarming_retry_api
from RECIPE_MODULES.fuchsia.testsharder.api import Shard
from RECIPE_MODULES.fuchsia.utils import nice_duration, pluralize
from RECIPE_MODULES.recipe_engine.swarming import api as swarming_api

if TYPE_CHECKING:
    from . import DEPS, TEST_API

# Name of the file produced by a testing task that contains results and outputs
# of the tests that were run.
TEST_SUMMARY_JSON = "summary.json"

# Limits on the number of failing test runs for which we read and
# attach logs to prevent exceeding Buildbucket build step size limits
# when there are massive test failures.
MAX_FAILING_TESTS_PER_TASK = 20
MAX_FAILING_TESTS_PER_BUILD = 100

# Shards with more than this many distinct real failed tests are treated as
# mass failures (matching the historical tefmocheck MassTestFailureCheck
# threshold).
MASS_TEST_FAILURE_THRESHOLD = 5

# Maximum UTF-8 byte length for sample_failure_message in the builder-level
# failure_modes output property so fleet-wide outages stay compact.
MAX_SAMPLE_FAILURE_MESSAGE_BYTES = 256

# Timeouts for per-shard result-processing steps, which otherwise have no
# bound and can hang until the build's execution timeout (e.g. during a
# ResultDB slowdown). Measured over 5 days (n~=50k each), `upload to resultdb`
# had a p99 of 55s and `tefmocheck` had a p99 of 16s (max 1,043s), so these
# leave a large margin.
RESULTDB_UPLOAD_TIMEOUT_SECS = 10 * 60
TEFMOCHECK_TIMEOUT_SECS = 5 * 60

# Property used to pass the CAS digest of test coverage metadata between builds.
TEST_CATEGORY_CAS_DIGEST_PROPERTY = "test_category_cas_digest"

# Defaults, ResultDB tag key, and output property for LUCI Analysis test
# stability exoneration in tefmocheck.
LUCI_ANALYSIS_HOST = "analysis.api.luci.app"
DEFAULT_MAX_EXONERATED_TESTS = 5
EXONERATION_DRY_RUN_TAG_KEY = "luci_exoneration_v2_dry_run"
EXONERATION_SUMMARY_PROPERTY = "exoneration_summary"

# These env vars cause botanist to only run an explicitly specified list
# of tests, skipping all others, for example when doing retries of
# failed tests in presubmit. If the allowlist is empty, all tests will
# be run.
#
# `TEST_ALLOWLIST_LENGTH` lists how many tests there are to run, and
# `TEST_ALLOWLIST_INDEX_N` variables specify the test at each index in
# the list of tests to run (starting from 0).
CQ_RETRY_TESTS_TO_RERUN_COUNT = "TEST_ALLOWLIST_LENGTH"
CQ_RETRY_TESTS_TO_RERUN_KEY = "TEST_ALLOWLIST_INDEX_{}"

# Category keys for fatal task and harness failure modes.
FAILURE_MODE_CATEGORY_INFRA = "infra"
FAILURE_MODE_CATEGORY_TASK_OR_SYSTEM = "task_or_system"

# Names of log files that are presented in the step logs and ResultDB.
LOGS_TO_PRESENT = (
    "stdout-and-stderr.txt",
    "serial_log.txt",
    "syslog.txt",
    "debug.txt",
)


def _entry_output_files(entry: Mapping[str, Any]) -> Sequence[str]:
    """Returns all output_files for an entry, prefixed with output_dir if present."""
    out_dir = entry.get("output_dir", "")
    files = entry.get("output_files") or ()
    if out_dir:
        return [f"{out_dir}/{f}" for f in files]
    return files


def _primary_failed_attempt(
    task: swarming_retry_api.TaskTracker,
) -> swarming_retry_api.Attempt:
    """Returns the latest failed attempt whose failure type (infra vs. non-infra)
    matches the task's overall failure classification (task.is_infra_failure).

    Requires task.failed to be True.
    """
    return [
        a
        for a in task.attempts
        if not a.success
        and (
            a.has_infra_failures if task.is_infra_failure else not a.has_infra_failures
        )
    ][-1]


@dataclasses.dataclass
class FuchsiaTestResults:
    """Represents the result of testing of a Fuchsia build.

    Attributes:
      from_fuchsia (bool): Whether the tests ran on Fuchsia.
      results_dir (Path): The directory that the test results have been moved
        into (out of task_output_dir).
      task_output_dir (Path): A directory containing the outputs of the swarming
        task that ran these tests. Anything that's in this directory will be
        uploaded to GCS when upload_results() is called.
      task_output_link (str): A link to the CAS record for this attempt.
      swarming_bot_id (str): The ID of the swarming bot that ran the task.
      swarming_task_id (str): The ID of the task that ran these tests.
      swarming_host (str): The swarming host that ran these tasks.
      env_name (str): The name of the environment that these tags ran in.
      shard_name (str): The name of the task that ran these tests.
      api (RecipeApi): The api to use for accessing recipe modules from this
        object.
      summary (dict): The contents of TEST_SUMMARY_JSON.
    """

    from_fuchsia: bool
    results_dir: Path | str
    task_output_dir: Path | str | None
    task_output_link: str
    controller_logs_link: str | None
    swarming_bot_id: str | None
    swarming_task_id: str
    swarming_host: str
    env_name: str
    shard_name: str
    summary: dict[str, Any]
    _api: DEPS
    # Files to upload to resultdb as invocation-level artifacts.
    # These should be relative paths to the results_dir.
    resultdb_artifacts: dict[str, None]

    # A mapping of relative paths to files in the results_dir containing
    # stdout+stderr data to strings containing those contents.
    outputs: dict[str, str] = dataclasses.field(default_factory=dict)

    # True if this set of TestResults corresponds to a skipped test shard.
    skipped: bool = False

    # Set lazily by `upload()`, not a parameter to __init__.
    snapshot_url: str | None = None

    # Set lazily by `_separate_tests_by_result()`, not a parameter to __init__.
    _pass_name_to_tests: dict[str, list[dict]] = dataclasses.field(
        init=False, default_factory=dict
    )
    _exonerated_name_to_tests: dict[str, list[dict]] = dataclasses.field(
        init=False, default_factory=dict
    )
    _fail_name_to_tests: dict[str, list[dict]] = dataclasses.field(
        init=False, default_factory=dict
    )
    _all_name_to_tests: dict[str, list[dict]] = dataclasses.field(
        init=False, default_factory=dict
    )

    # Constants representing the result of running a test. These enumerate the
    # values of the 'results' field of the entries in the summary.json file
    # obtained from the target device. Any other value is considered to
    # represent a failure.
    _TEST_RESULT_PASS = "PASS"
    _TEST_RESULT_FAIL = "FAIL"
    _TEST_RESULT_TIMEOUT = "ABORT"
    _TEST_RESULT_SKIP = "SKIP"
    _TEST_RESULT_INFRA_FAIL = "INFRA_FAIL"
    _TEST_RESULT_EXONERATED = "EXONERATED"
    _TEST_RESULT_PRECLUDED = "PRECLUDED"

    _NON_FAILURE_TEST_RESULTS = frozenset(
        {
            _TEST_RESULT_PASS,
            _TEST_RESULT_SKIP,
            _TEST_RESULT_EXONERATED,
        }
    )

    @classmethod
    def from_skipped_shard(cls, api: Any, shard: Shard) -> FuchsiaTestResults:
        """Generate a FuchsiaTestResults from a skipped test shard.

        Args:
            api (RecipeApi): The api to use for accessing recipe modules from this
                object.
            shard (testsharder.Shard): The test shard to generate results for.

        Returns:
            A FuchsiaTestResults object containing the results of the shard if
            the shard contains a summary, None if it does not.
        """
        return cls(
            from_fuchsia=shard.targets_fuchsia,
            results_dir="",
            task_output_dir="",
            task_output_link="",
            controller_logs_link="",
            swarming_bot_id="",
            swarming_task_id="",
            swarming_host="",
            env_name=shard.env_name,
            shard_name=shard.name,
            _api=api,
            skipped=True,
            summary=shard.summary_if_skipped,
            resultdb_artifacts={},
        )

    @property
    def logs_to_present(self) -> list[str]:
        """The logs to present in the step logs."""
        return [
            self._api.testing_requests.TEST_TASK_OUTPUT_FILE,
            *LOGS_TO_PRESENT,
        ]

    @property
    def passed_tests(self) -> list[dict[str, Any]]:
        """All entries in |self._outputs| for tests that passed."""
        self._separate_tests_by_result()
        passed_tests = []
        for tests in self._pass_name_to_tests.values():
            passed_tests.extend(tests)
        return passed_tests

    @property
    def distinct_passed_tests(self) -> list[str]:
        """All entries in |self._outputs| for  distinct tests that passed."""
        self._separate_tests_by_result()
        passed_tests = []
        for name in self._pass_name_to_tests:
            passed_tests.append(name)
        return passed_tests

    @property
    def distinct_executed_tests(self) -> set[str]:
        """Returns distinct non-skipped test names executed in this summary."""
        self._separate_tests_by_result()
        return (
            set(self._pass_name_to_tests)
            | set(self._exonerated_name_to_tests)
            | set(self._fail_name_to_tests)
        )

    @property
    def failed_tests(self) -> list[dict[str, Any]]:
        """All entries in |self._outputs| for tests that failed."""
        self._separate_tests_by_result()
        failed_tests = []
        for name, tests in self._fail_name_to_tests.items():
            # Only terminal non-failing results (PASS, SKIP, EXONERATED) clear an earlier failure.
            if (
                self._all_name_to_tests[name][-1]["result"]
                not in self._NON_FAILURE_TEST_RESULTS
            ):
                failed_tests.extend(tests)
        return failed_tests

    @property
    def real_failed_tests(self) -> list[dict[str, Any]]:
        """All failed runnable tests, excluding synthetic tefmocheck failure modes."""
        return [
            test
            for test in self.failed_tests
            if not test.get("is_testing_failure_mode")
        ]

    @property
    def has_mass_test_failure(self) -> bool:
        """Whether more than MASS_TEST_FAILURE_THRESHOLD distinct real tests failed."""
        return (
            len({t["name"] for t in self.real_failed_tests})
            > MASS_TEST_FAILURE_THRESHOLD
        )

    @property
    def exonerated_tests(self) -> list[dict[str, Any]]:
        """All entries in |self._outputs| for tests that were exonerated."""
        self._separate_tests_by_result()
        exonerated_tests = []
        for tests in self._exonerated_name_to_tests.values():
            exonerated_tests.extend(tests)
        return exonerated_tests

    @property
    def dry_run_exonerated_tests(self) -> list[dict[str, Any]]:
        """All failed test entries tagged as dry-run exoneration candidates."""
        return [
            test
            for test in self.failed_tests
            if any(
                tag.get("key") == EXONERATION_DRY_RUN_TAG_KEY
                and tag.get("value") == "true"
                for tag in (test.get("tags") or ())
            )
        ]

    @property
    def exoneration_error(self) -> str | None:
        """Error message if tefmocheck stability exoneration failed to run."""
        return self.summary.get("exoneration_error")

    def _all_precluded(self, tests: Iterable[Mapping[str, Any]]) -> bool:
        """Returns True if every test in tests has result PRECLUDED."""
        return all(t.get("result") == self._TEST_RESULT_PRECLUDED for t in tests)

    @property
    def flaked_tests(self) -> list[dict[str, Any]]:
        """All entries in |self._outputs| for tests that flaked."""
        self._separate_tests_by_result()
        flaked_tests = []
        for name, tests in self._fail_name_to_tests.items():
            # If the last run passed, consider this a flake unless all previous
            # failures were precluded.
            if self._all_name_to_tests[name][-1]["result"] == self._TEST_RESULT_PASS:
                if not self._all_precluded(tests):
                    flaked_tests.extend(tests)
        return flaked_tests

    @property
    def skipped_tests(self) -> list[dict[str, Any]]:
        """All entries in |self._outputs| for tests that skipped."""
        self._separate_tests_by_result()
        skipped_tests = []
        for name, tests in self._all_name_to_tests.items():
            if self._all_name_to_tests[name][-1]["result"] == self._TEST_RESULT_SKIP:
                skipped_tests.extend(tests)
        return skipped_tests

    @property
    def perf_files(self) -> list[str]:
        """Relative paths in results_dir to performance test output files."""
        if self.skipped:
            return []
        # Read output_files from the already-parsed summary.json (which
        # testrunner populates by walking each test's output directory) so we
        # don't have to spawn a subprocess step per shard to scan results_dir on
        # disk. Go serializes empty lists as null, hence the `or []`s. Test
        # case output files are relative to the test's `output_dir`, which is
        # empty for tefmocheck's synthetic tests.
        files = []
        for test in self.summary["tests"] or []:
            for entry in [test, *(test.get("cases") or [])]:
                for output_file in entry.get("output_files") or []:
                    if output_file.endswith((".fuchsiaperf.json", ".freeform.json")):
                        files.append(
                            self._api.path.join(test["output_dir"], output_file)
                        )
        return files

    def _is_effective_infra_failure(self, failure: Mapping[str, Any]) -> bool:
        """Returns whether a failure mode dict or entry represents an effective infra failure."""
        category = failure.get("category", "")
        return category == "infra" or (
            category == "infra_or_system" and not self._api.buildbucket_util.is_tryjob
        )

    @property
    def failure_mode(self) -> dict[str, Any]:
        """Returns the failure_mode summary for this attempt from summary.json."""
        return (self.summary or {}).get("failure_mode") or {}

    @property
    def failure_mode_failures(self) -> list[dict[str, Any]]:
        """Returns the list of failure mode entries from summary.json."""
        return self.failure_mode.get("failures") or []

    @property
    def fatal_failure_mode_entries(self) -> list[dict[str, Any]]:
        """Returns fatal failure mode entries from summary.json.

        Falls back to the top-level failure_mode defensively if failures is empty
        or missing when result == 'FAIL'.
        """
        entries = [
            entry
            for entry in self.failure_mode_failures
            if entry.get("result") == "FAIL"
        ]
        # We never expect to need this fallback because tefmocheck sets both
        # failure_mode["result"] and failures to equivalent states:
        # failure_mode["result"] == "FAIL" if and only if failures contains at
        # least one entry with result == "FAIL". However, we fall back to the
        # top-level failure_mode defensively so fatal_failure_modes is guaranteed
        # non-empty whenever a fatal failure mode occurred, preventing an
        # unclassified builder failure if failures is empty or missing.
        if not entries and self.failure_mode.get("result") == "FAIL":
            return [self.failure_mode]
        return entries

    @property
    def fatal_failure_modes(self) -> dict[str, list[str]]:
        """Returns fatal failure mode check names grouped by category ('infra' or 'task_or_system')."""
        modes: dict[str, list[str]] = collections.defaultdict(list)
        for entry in self.fatal_failure_mode_entries:
            category = (
                FAILURE_MODE_CATEGORY_INFRA
                if self._is_effective_infra_failure(entry)
                else FAILURE_MODE_CATEGORY_TASK_OR_SYSTEM
            )
            name = entry.get("name") or "unknown"
            modes[category].append(name)
        return dict(modes)

    @property
    def has_fatal_failure_mode(self) -> bool:
        """Returns whether a fatal failure mode occurred on this attempt."""
        return bool(self.fatal_failure_modes)

    @property
    def has_flaky_failure_mode(self) -> bool:
        """Returns whether a flaky failure mode occurred on this attempt."""
        return self.failure_mode.get("result") == "FLAKY" or any(
            f.get("result") == "FLAKY" for f in self.failure_mode_failures
        )

    @property
    def has_flakes(self) -> bool:
        """Returns whether this attempt had flaky tests or flaky failure modes."""
        return bool(self.flaked_tests) or self.has_flaky_failure_mode

    @property
    def has_infra_failures(self) -> bool:
        """Returns whether any failure on this attempt was an infrastructure failure.

        Within a single Swarming attempt, a host or environment failure (such as
        a mid-run package server or transport drop) can directly cause running
        tests on the same bot to fail, so infra failures take causal precedence
        for coloring the attempt.
        """
        return bool(self.fatal_failure_modes.get(FAILURE_MODE_CATEGORY_INFRA)) or any(
            failed_test["result"] == self._TEST_RESULT_INFRA_FAIL
            for failed_test in self.failed_tests
        )

    def _separate_tests_by_result(self) -> None:
        """Separates entries in |self._outputs| into maps based on test result.

        Passed tests will be stored in self._pass_name_to_tests, exonerated
        tests in self._exonerated_name_to_tests, and failed tests in
        self._fail_name_to_tests.
        """
        if (
            not self._pass_name_to_tests
            or not self._exonerated_name_to_tests
            or not self._fail_name_to_tests
        ):
            self._pass_name_to_tests = collections.defaultdict(list)
            self._exonerated_name_to_tests = collections.defaultdict(list)
            self._fail_name_to_tests = collections.defaultdict(list)
            self._all_name_to_tests = collections.defaultdict(list)
            for test in self.summary.get("tests") or ():
                # Skip synthetic tefmocheck tests when failure_mode is present.
                # TODO(b/527958327): Always skip is_testing_failure_mode once
                # legacy tefmocheck mocks/binaries all populate failure_mode.
                if self.failure_mode and test.get("is_testing_failure_mode"):
                    if self.failure_mode.get("result") == "PASS" and test[
                        "result"
                    ] not in (self._TEST_RESULT_PASS, self._TEST_RESULT_SKIP):
                        raise ValueError(
                            f"tefmocheck test {test['name']!r} had result "
                            f"{test['result']!r} despite failure_mode.result == 'PASS'"
                        )
                    continue
                name = test["name"]
                self._all_name_to_tests[name].append(test)
                if test["result"] == self._TEST_RESULT_PASS:
                    self._pass_name_to_tests[test["name"]].append(test)
                elif test["result"] == self._TEST_RESULT_EXONERATED:
                    self._exonerated_name_to_tests[test["name"]].append(test)
                elif test["result"] != self._TEST_RESULT_SKIP:
                    self._fail_name_to_tests[test["name"]].append(test)

    def present_tests(self, show_failures_in_red: bool) -> None:
        def _attach_step_logs(
            step: step_data.StepData,
            output_files: Iterable[str],
        ) -> None:
            for output_file in dict.fromkeys(output_files):
                log_name = self._api.path.basename(output_file)
                if log_name not in self.logs_to_present:
                    continue
                # This will hit the cache and not run any steps.
                if output_file in self.outputs:
                    output = self.outputs[output_file]
                    if not output.strip():
                        log_name += " (empty)"
                    step.presentation.logs[log_name] = output.splitlines()

        # Present task/harness failure modes before individual failed tests so a
        # root-cause failure mode and its debug.txt log are never crowded out if
        # more than MAX_FAILING_TESTS_PER_TASK tests also failed.
        for entry in self.failure_mode_failures:
            step_name, summary_text = self._failure_mode_step_details(entry)
            step = self._api.step.empty(step_name)
            _attach_step_logs(step, _entry_output_files(entry))
            step.presentation.step_summary_text = summary_text
            if show_failures_in_red and entry.get("result") == "FAIL":
                step.presentation.status = (
                    self._api.step.INFRA_FAILURE
                    if self._is_effective_infra_failure(entry)
                    else self._api.step.FAILURE
                )

        task_failed_test_count = 0
        omitted_count = 0
        limit_reason = ""

        tests_to_present = []
        for test in self.failed_tests + self.flaked_tests:
            task_failed_test_count += 1
            if (
                self._api.testing._build_failed_test_count
                >= MAX_FAILING_TESTS_PER_BUILD
            ):
                omitted_count += 1
                limit_reason = f"build limit of {MAX_FAILING_TESTS_PER_BUILD}"
                continue
            if task_failed_test_count > MAX_FAILING_TESTS_PER_TASK:
                omitted_count += 1
                limit_reason = f"task limit of {MAX_FAILING_TESTS_PER_TASK}"
                continue

            tests_to_present.append(test)
            self._api.testing._build_failed_test_count += 1

        for test in tests_to_present:
            infra_failure = False
            is_precluded = test["result"] == self._TEST_RESULT_PRECLUDED
            if test["result"] == self._TEST_RESULT_TIMEOUT:
                status = "timed out"
            elif is_precluded:
                status = "precluded"
            else:
                if test["result"] == self._TEST_RESULT_INFRA_FAIL:
                    infra_failure = True
                status = "failed"

            step = self._api.step.empty(f"{status}: {test['name']}")
            _attach_step_logs(
                step,
                _entry_output_files(test),
            )

            # If present, show the build label to aid debugging.
            summary_text = ""
            label = test.get("source_label")
            if label:
                summary_text = f"{label}\n\n"
            if is_precluded:
                step.presentation.step_summary_text = f"{summary_text}Test suite was not executed because the shard stopped early or hit a prior failure/timeout."
            else:
                step.presentation.step_summary_text = f"{summary_text}See extra test artifacts (if available) in Test Results tab."

            if infra_failure:
                step.presentation.status = self._api.step.INFRA_FAILURE
            elif show_failures_in_red:
                step.presentation.status = self._api.step.FAILURE

        if omitted_count > 0:
            step = self._api.step.empty(
                f"and {omitted_count} more failing test runs ({limit_reason} reached)"
            )
            step.presentation.step_summary_text = (
                f"Omitted presenting logs for {omitted_count} "
                f"failing test runs to prevent exceeding build step limits."
            )

        # There's recipe overhead that makes step creation slow, which we mitigate
        # by cramming all the passed tests into a single step. We also skip
        # presenting stdio since it's generally only useful if the test failed.
        with self._api.step.nest("all passed tests") as pres:
            pres.step_summary_text = pluralize("passed test", self.passed_tests)
            pres.step_text = self._passed_tests_text(self.passed_tests)

    def _passed_tests_text(self, tests: Sequence[Mapping[str, Any]]) -> str:
        """Format test names for presentation in Milo.

        If a single test ran many times in a row, we'll compress those runs
        into a single line with a run count, to improve readability.
        """
        test_names = [t["name"] for t in tests]
        lines = []
        current_test_count = 0
        for i, test_name in enumerate(test_names):
            current_test_count += 1
            # If we've reached the last test OR the next test has a different
            # name then we've reached the end of a repeated streak of running a
            # single test, so add a line of text for that streak.
            if i + 1 >= len(test_names) or test_names[i + 1] != test_name:
                # Surround test names in backticks so that Milo's markdown
                # renderer doesn't try to parse them as markdown.
                line = f"`{test_name}`"
                if current_test_count > 1:
                    line += f" ({int(current_test_count)} runs)"
                lines.append(line)
                current_test_count = 0

        # Start with a newline to prevent the first test from showing up on
        # the same line as the step name.
        return "".join("\n" + l for l in lines)

    @staticmethod
    def _failure_mode_step_details(
        entry: Mapping[str, Any],
    ) -> tuple[str, str]:
        """Returns (step_name, summary_text) for a failure mode entry."""
        name = entry["name"]
        category = entry.get("category")
        label = f"{category}: {name}" if category else name
        if entry.get("result") == "FLAKY":
            step_name = f"failure mode: {label} (flaky)"
        else:
            step_name = f"failure mode: {label}"
        failure_msg = entry.get("failure_message")
        summary_text = f"`{name}`: {failure_msg}" if failure_msg else f"`{name}`"
        return step_name, summary_text

    def get_output(self, output_path: str) -> str:
        """Returns the contents of the file at output_path.

        The output_path should be a relative path to the results_dir.
        """
        if output_path not in self.outputs:
            assert isinstance(self.results_dir, Path)
            self.outputs[output_path] = self._api.file.read_text(
                f"read {output_path}",
                self.results_dir / output_path,
                # We're returning the log contents to be attached to other
                # steps, so no need to log them here.
                include_log=False,
            )
        return self.outputs[output_path]

    def upload_to_resultdb(
        self, oi: TestOrchestrationInputs, step_name: str = "upload to resultdb"
    ) -> None:
        if not self.summary or not self._api.resultdb.enabled or not oi.resultdb:
            return

        variants = self._api.testing._resultdb_variants(
            oi, self.shard_name, self.env_name
        )
        tags = {
            "shard_name": self.shard_name,
            "bucket": self._api.buildbucket.build.builder.bucket,
            "builder": self._api.buildbucket.build.builder.builder,
        }
        if self._api.properties.get("sheriff_rotations"):
            tags["is_gardened_builder"] = "true"
        # Skipped test shards will not have swarming bot ID and task ID set.
        if not self.skipped:
            tags["swarming_task_id"] = self.swarming_task_id
            tags["swarming_task_url"] = (
                f"https://{self.swarming_host}/task?id={self.swarming_task_id}"
            )
            # Tasks that failed with NO_RESOURCE will not have a bot ID.
            if self.swarming_bot_id:
                tags["swarming_bot_id"] = self.swarming_bot_id
                tags["swarming_bot_url"] = (
                    f"https://{self.swarming_host}/bot?id={self.swarming_bot_id}"
                )
            if self.task_output_link:
                tags["cas_outputs"] = self.task_output_link
            if self.controller_logs_link:
                tags["controller_logs"] = self.controller_logs_link
            if self.snapshot_url:
                tags["fsv_snapshot"] = (
                    f"http://go/fsv?from={self._api.url.quote(self.snapshot_url)}"
                )

        cmd = [oi.resultdb, "--summary", self._api.json.input(self.summary)]
        if self.results_dir:
            cmd += ["--output", self.results_dir]
        for k, v in tags.items():
            cmd += ["--tag", f"{k}:{v}"]
        for artifact in self.resultdb_artifacts:
            cmd += ["--invocation-artifact", artifact]

        try:
            self._api.step(
                step_name,
                self._api.resultdb.wrap(
                    cmd, base_variant=variants, include=True, inherit_sources=True
                ),
                infra_step=True,
                timeout=RESULTDB_UPLOAD_TIMEOUT_SECS,
            )
        except self._api.step.StepFailure as e:
            if not e.had_timeout:
                raise
            raise self._api.step.InfraFailure(
                f"{step_name} timed out after "
                f"{nice_duration(RESULTDB_UPLOAD_TIMEOUT_SECS)}"
            ) from e

    def upload_snapshot(self, gcs_bucket: str) -> None:
        assert isinstance(self.results_dir, Path)
        snapshot_path = self.results_dir / self._api.testing_requests.SNAPSHOT_NAME
        self._api.path.mock_add_paths(snapshot_path)
        if not self._api.path.exists(snapshot_path):  # pragma: no cover
            return
        # Hash the shard name to reduce the length of long shard names. The max
        # size for the snapshot link is 256 bytes.
        hashed_shard_name = hashlib.sha256(self.shard_name.encode()).hexdigest()
        snapshot_gcs_path = "/".join(
            [
                # Namespace to avoid collision across shards and attempts.
                hashed_shard_name,
                self.swarming_task_id,
                self._api.testing_requests.SNAPSHOT_NAME,
            ]
        )
        self._api.gsutil.upload_namespaced_file(
            source=snapshot_path,
            bucket=gcs_bucket,
            subpath=snapshot_gcs_path,
            name=f"upload {self._api.testing_requests.SNAPSHOT_NAME} to GCS",
        )
        self.snapshot_url = self._api.gsutil.http_url(
            bucket=gcs_bucket,
            dest=self._api.gsutil.namespaced_gcs_path(snapshot_gcs_path),
        )

    def run_triage(
        self,
        triage_tool: Path,
        triage_sources: Sequence[Path],
        triage_sources_root: Path,
    ) -> step_data.StepData | None:
        assert isinstance(self.results_dir, Path)
        snapshot_zip = self.results_dir / self._api.testing_requests.SNAPSHOT_NAME
        self._api.path.mock_add_paths(snapshot_zip)
        if not self._api.path.exists(snapshot_zip):  # pragma: no cover
            return
        with (
            self._api.step.nest("run triage"),
            self._api.context(cwd=triage_sources_root),
        ):
            snapshot_dir = self._api.path.mkdtemp("snapshot")
            self._api.archive.extract(
                "extract snapshot", archive_file=snapshot_zip, output=snapshot_dir
            )
            cmd = (
                [triage_tool]
                + [f"--config={f}" for f in triage_sources]
                + ["--data", snapshot_dir]
            )
            output_file = "triage_output"
            self.resultdb_artifacts[output_file] = None
            return self._api.step(
                "triage",
                cmd,
                # The triage tool returns a non-zero exit code when it detects
                # any violations or errors. We don't want to fail in this case,
                # but just write the output to a file for analysis.
                ok_ret="any",
                stdout=self._api.raw_io.output_text(
                    # Write to the results_dir so it gets uploaded to ResultDB.
                    leak_to=self.results_dir / output_file
                ),
                step_test_data=lambda: cast(
                    recipe_test_api.RecipeTestApi, self._api.raw_io.test_api
                ).stream_output_text("triage info"),
            )


class Task(swarming_retry_api.TriggeredTask):
    """Task processes and presents results of testing Swarming tasks."""

    def __init__(
        self,
        request: swarming_api.TaskRequest,
        api: Any,
        orchestration_inputs: TestOrchestrationInputs,
        debug_symbol_url: str,
        gcs_bucket: str | None,
        upload_to_catapult: bool,
        retry_task_on_test_failure: bool = False,
        abort_early_if_failed: bool = False,
        skip_exoneration: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(request, api, **kwargs)
        self._orchestration_inputs = orchestration_inputs
        self._debug_symbol_url = debug_symbol_url
        self._gcs_bucket = gcs_bucket
        self._upload_to_catapult = upload_to_catapult
        self._skip_exoneration = skip_exoneration
        tags = dict(tag.split(":", 1) for tag in request.tags or ())
        # Task-level retries act as the workload's flake-retry budget when
        # in-task testrunner retries are disabled (whole-shard perf/isolated
        # retries or boot tests).
        self.retry_to_deflake = (
            retry_task_on_test_failure
            or tags.get("is_boot_test", "false") == "true"
            or tags.get("is_perf", "false") == "true"
        )
        # Abort on test failures that are likely due to the change being tested
        # to decrease true rejection time.
        self.abort_early_if_failed = abort_early_if_failed
        # Test shards with the 'multiplied:' prefix come from
        # tools/integration/testsharder/shard.go in fuchsia.git. They were
        # specifically created to run a test or set of tests many times to look
        # for flakes. It doesn't make sense to retry these when they fail--the
        # goal is to see if they fail not to get them to pass.
        if api.testing.shard_is_multiplied(self.name):
            self.max_attempts = 1
            self.abort_early_if_failed = True

    def launch(self, priority_boost_amount: int) -> swarming_retry_api.Attempt:
        """Launches a swarming task attempt.

        It also initializes the test_results field on the returned
        swarming_retry.Attempt to None so that the field will be set even if
        the attempt is not completed or the result processing fails.
        """
        attempt = super().launch(priority_boost_amount)
        attempt.test_results = None
        return attempt

    def controller_logs_url(self, result: swarming_api.TaskResult) -> str:
        controller_id = ""
        pools = ""
        for kvpair in result.raw["results"].get("bot_dimensions", []):
            if kvpair["key"] == "controller":
                controller_id = kvpair["value"][0]
            elif kvpair["key"] == "pool":
                pools = ",".join(kvpair["value"])
        if (
            not controller_id
            or not pools
            or not result.started_ts
            or not result.completed_ts
        ):
            return ""
        start_time = result.started_ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        end_time = result.completed_ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        return f"http://go/fxif-klog/{'dev' if 'dev' in pools else 'prod'}/{controller_id}/{start_time}/{end_time}"

    def process_result(self, attempt: swarming_retry_api.Attempt) -> None:
        """Processes the results produced by a test shard."""
        assert attempt.result
        assert attempt.host is not None
        result = attempt.result
        assert result.name is not None
        assert result.output_dir is not None
        assert result.state is not None

        if result.cas_outputs:
            attempt.task_outputs_link = result.cas_outputs.url

        @dataclasses.dataclass
        class _LogToProcess:
            name: str
            path: Path
            test_data: str = ""

        swarming_summary_path = self._api.path.mkstemp(result.id)
        self._api.file.write_raw(
            "write swarming summary JSON",
            swarming_summary_path,
            self._api.json.dumps(result.raw),
        )

        tefmocheck_cmd = [
            self._orchestration_inputs.tefmocheck,
            "-swarming-summary-json",
            swarming_summary_path,
            "-swarming-host",
            attempt.host,
        ]

        swarming_output = _LogToProcess(
            name=self._api.testing_requests.TEST_TASK_OUTPUT_FILE,
            path=result.output_dir.joinpath(
                self._api.testing_requests.TEST_TASK_OUTPUT_FILE
            ),
        )
        # infra_and_test_std_and_klog.txt (i.e. the swarming task stdio) is
        # returned via the Swarming API rather than being included in the CAS
        # outputs. Copy it to the task output directory so it can be treated
        # like other task logs.
        self._api.path.mock_add_paths(result.text_output_file)
        self._api.file.copy(
            f"copy {swarming_output.name}",
            result.text_output_file,
            swarming_output.path,
        )

        to_process = [swarming_output]

        # Flag names from
        # https://fuchsia.googlesource.com/fuchsia/+/main/tools/testing/tefmocheck/cmd/main.go
        logs_to_tefmo_flags = {
            self._api.testing_requests.TEST_TASK_OUTPUT_FILE: "-swarming-output",
        }

        for log_dir, flag_name in (
            (self._api.testing_requests.SYSLOG_DIR, "-syslog"),
            (self._api.testing_requests.SERIAL_LOG_DIR, "-serial-log"),
        ):
            for log_name, log_path in result.outputs.items():
                if self._api.path.isdir(log_path) or not log_name.startswith(log_dir):
                    continue
                self._api.path.mock_add_paths(log_path)
                log_basename = self._api.path.basename(log_path)
                logs_to_tefmo_flags[log_basename] = flag_name
                to_process.append(
                    _LogToProcess(
                        name=log_basename,
                        path=log_path,
                        test_data="extra log contents",
                    )
                )

        # Tasks that do not run against a fuchsia target will always have the OS
        # in the name.
        targets_fuchsia = not any(
            os_name in result.name.lower() for os_name in ("linux", "mac")
        )

        targets_linux = "linux" in result.name.lower()

        # Some non-Fuchsia logs should already be symbolized, and attempting to
        # use the symbolizer may fail, if e.g. it was built on Mac and this is
        # running on Linux. For Linux and Fuchsia symbolizing should not fail.
        if targets_fuchsia or targets_linux:
            self._api.symbolize.in_place(
                symbolizer_tool=self._orchestration_inputs.symbolizer_tool,
                paths=[log.path for log in to_process],
                name="symbolize logs",
                debug_symbol_url=self._debug_symbol_url,
            )

        for log in to_process:
            if tefmocheck_flag_name := logs_to_tefmo_flags.get(log.name):
                tefmocheck_cmd.extend((tefmocheck_flag_name, log.path))

        test_results_dir = self._api.testing.extract_test_results(
            step_name="extract results", task_result=result
        )

        # Copy logs to test_results_dir. We look for artifacts from
        # test_results_dir to upload to ResultDB.
        for log in to_process:
            self._api.file.copy(
                f"copy {log.name}", log.path, test_results_dir / log.name
            )

        tags = dict(tag.split(":", 1) for tag in self._request.tags or ())
        env_name = tags[self._api.testing_requests.TEST_ENVIRONMENT_TAG_NAME]

        tefmocheck_cmd.extend(("-outputs-dir", test_results_dir))
        summary_json_path = test_results_dir / TEST_SUMMARY_JSON

        if self._api.path.exists(summary_json_path):
            tefmocheck_cmd.extend(("-test-summary-json", summary_json_path))
            # Multiplied shards, isolated Multiply: shards (STOP_ON_FAILURE),
            # and repeated-shard runs (runs_per_shard > 1) exist to surface
            # flakes or benchmark variance, so skip passing -exoneration-config.
            if not self._skip_exoneration and (
                exoneration_config := self._api.testing._exoneration_config(
                    self._orchestration_inputs,
                    self._api.testing.shard_name_from_task(result.name),
                    env_name,
                )
            ):
                exoneration_config_path = self._api.path.mkstemp(
                    f"{result.id}_exoneration"
                )
                self._api.file.write_json(
                    "write tefmocheck exoneration config",
                    exoneration_config_path,
                    exoneration_config,
                )
                tefmocheck_cmd.extend(("-exoneration-config", exoneration_config_path))

        for abs_path in self._orchestration_inputs.tefmocheck_config_sources:
            tefmocheck_cmd.extend(("-checks-config", abs_path))

        tefmocheck_cmd.extend(
            ("-json-output", self._api.json.output(add_json_log=False))
        )
        try:
            summary = self._api.step(
                "tefmocheck",
                tefmocheck_cmd,
                step_test_data=lambda: self._api.json.test_api.output({}),
                timeout=TEFMOCHECK_TIMEOUT_SECS,
            ).json.output
        except self._api.step.StepFailure as e:
            if not e.had_timeout:
                raise
            raise self._api.step.InfraFailure(
                f"tefmocheck timed out after {nice_duration(TEFMOCHECK_TIMEOUT_SECS)}"
            ) from e
        # The env name should look like {device_type}-{target_arch}.
        env_name_parts = env_name.split("-", 1)
        if targets_fuchsia and (
            not self._api.emu.is_emulator_type(env_name_parts[0])
            or env_name_parts[1] == "arm64"
        ):
            attempt.controller_logs_link = self.controller_logs_url(result)

        test_results = FuchsiaTestResults(
            from_fuchsia=targets_fuchsia,
            results_dir=test_results_dir,
            swarming_task_id=result.id,
            swarming_bot_id=result.bot_id,
            swarming_host=attempt.host,
            shard_name=self._api.testing.shard_name_from_task(result.name),
            env_name=env_name,
            _api=self._api,
            task_output_dir=result.output_dir,
            task_output_link=result.cas_outputs.url if result.cas_outputs else "",
            controller_logs_link=attempt.controller_logs_link,
            summary=summary,
            resultdb_artifacts={log.name: None for log in to_process},
        )

        failure_mode_logs: dict[str, None] = {}
        for entry in test_results.failure_mode_failures:
            for output_file in _entry_output_files(entry):
                if self._api.path.basename(output_file) in LOGS_TO_PRESENT:
                    failure_mode_logs[output_file] = None
        test_results.resultdb_artifacts.update(failure_mode_logs)
        attempt.test_results = test_results
        attempt.has_infra_failures = test_results.has_infra_failures
        attempt.exonerated = (
            len(test_results.failed_tests) == 0
            and len(test_results.exonerated_tests) > 0
            and not test_results.has_fatal_failure_mode
        )
        flaked_tests = test_results.flaked_tests
        failed_tests = test_results.failed_tests
        real_failed_tests = test_results.real_failed_tests
        if test_results.has_flakes:
            attempt.has_flakes = True

        # Start with fatal infrastructure failure modes from summary.json.
        infra_names = list(
            test_results.fatal_failure_modes.get(FAILURE_MODE_CATEGORY_INFRA, ())
        )
        # Append any individual tests that experienced an infrastructure failure.
        for test in failed_tests:
            if test["result"] == test_results._TEST_RESULT_INFRA_FAIL:
                infra_names.append(test["name"])

        task_or_system_failure_modes = test_results.fatal_failure_modes.get(
            FAILURE_MODE_CATEGORY_TASK_OR_SYSTEM, ()
        )

        failure_mode_desc = ""
        if infra_names:
            failure_mode_desc = f"infra failure: {', '.join(sorted(set(infra_names)))}"
        elif task_or_system_failure_modes:
            failure_mode_desc = (
                f"failure mode: {', '.join(sorted(set(task_or_system_failure_modes)))}"
            )

        if not result.success:
            if result.state == self._api.swarming.TaskState.COMPLETED:
                # The task will have state COMPLETED even if it had a non-zero
                # exit code, so show a more helpful message than "completed".
                base_status = "task failed"
            else:
                # "BOT_DIED" -> "bot died"
                base_status = result.state.name.lower().replace("_", " ")
            attempt.failure_reason = (
                f"{base_status} ({failure_mode_desc})"
                if failure_mode_desc
                else base_status
            )
        else:
            parts = []
            if failure_mode_desc:
                parts.append(failure_mode_desc)
            if failed_tests:
                parts.append(f"{pluralize('test', failed_tests)} failed")
            if parts:
                attempt.failure_reason = ", ".join(parts)

        if result.success and failed_tests:
            # Only retry if all the failures are testing_failure_mode checks.
            # Sometimes, a problem can occur in the system that causes all tests
            # to fail after that point, in which case we should retry.
            # The number of failed tests to check for in this case should match
            # that of the mass_test_failure_check here:
            # https://fuchsia.googlesource.com/fuchsia/+/e2f3065a52c5bd69090d0c2dcd8cbc76a75d601c/tools/testing/tefmocheck/cmd/main.go#125
            should_retry = not real_failed_tests or test_results.has_mass_test_failure
            if not self.retry_to_deflake and not should_retry:
                self.max_attempts = 1
        if not attempt.success or attempt.has_flakes:
            attempt.logs[TEST_SUMMARY_JSON] = self._api.json.dumps(summary, indent=2)
            for log in to_process:
                attempt.logs[log.name] = self._api.file.read_text(
                    f"read {log.name}",
                    log.path,
                    test_data=log.test_data,
                    include_log=False,
                )
            # Log the contents of each output file mentioned in the summary.
            # Note this assumes the outputs are all valid UTF-8 (See fxb/9500).
            for output_name, output_path in test_results.summary.get(
                "outputs", {}
            ).items():
                attempt.logs[output_name] = test_results.get_output(output_path)
        already_symbolized = {log.name for log in to_process}
        test_logs_to_symbolize: dict[Path, None] = {
            test_results_dir / log: None
            for log in failure_mode_logs
            if (
                log not in already_symbolized
                and self._api.path.basename(log)
                != self._api.testing_requests.TEST_TASK_OUTPUT_FILE
            )
        }
        logs_to_read: dict[str, None] = dict(failure_mode_logs)
        task_failed_test_count = 0
        # Exonerated test logs are symbolized in place for ResultDB upload, while
        # step-level log presentation only reads unexonerated failures and flakes.
        for test in failed_tests + flaked_tests + test_results.exonerated_tests:
            is_presented = test["result"] != test_results._TEST_RESULT_EXONERATED
            if is_presented:
                task_failed_test_count += 1
            for output_file in _entry_output_files(test):
                log_basename = self._api.path.basename(output_file)
                if log_basename in test_results.logs_to_present:
                    if (
                        output_file not in already_symbolized
                        and log_basename
                        != self._api.testing_requests.TEST_TASK_OUTPUT_FILE
                    ):
                        # Symbolize logs to present except for invocation-level
                        # logs (such as the task output file, syslog, or serial
                        # log) which were already symbolized along with other
                        # invocation-level logs.
                        test_logs_to_symbolize[test_results_dir / output_file] = None
                    if (
                        is_presented
                        and task_failed_test_count <= MAX_FAILING_TESTS_PER_TASK
                    ):
                        logs_to_read[output_file] = None

        if test_logs_to_symbolize and (targets_fuchsia or targets_linux):
            self._api.symbolize.in_place(
                symbolizer_tool=self._orchestration_inputs.symbolizer_tool,
                paths=list(test_logs_to_symbolize),
                name="symbolize test failure logs",
                debug_symbol_url=self._debug_symbol_url,
            )

        if logs_to_read:
            # Proactively read the log to populate self.outputs, avoiding noisy
            # steps to read the logs during test result presentation.
            with self._api.step.nest("read test logs"):
                for output_file in logs_to_read:
                    test_results.get_output(output_file)

        triage_step = test_results.run_triage(
            self._orchestration_inputs.triage,
            self._orchestration_inputs.triage_sources,
            self._orchestration_inputs.triage_sources_root,
        )
        if triage_step:
            attempt.logs["triage_output"] = triage_step.stdout.splitlines()

        # Upload the snapshot for integration with fsv.
        if test_results.results_dir and self._gcs_bucket:
            test_results.upload_snapshot(self._gcs_bucket)

        test_results.upload_to_resultdb(self._orchestration_inputs)

        if self._upload_to_catapult and test_results.results_dir:
            self._api.catapult.upload_test_outputs(test_results.results_dir)

    def present_attempt(
        self,
        task_step_presentation: recipe_api.StepPresentation,
        attempt: swarming_retry_api.Attempt,
        category: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Present an Attempt when summarizing results at the end of the run.

        Args:
          task_step_presentation (StepPresentation): step presentation for the task
          attempt (Attempt): the Attempt to present
          category (str): the group of tasks ('passes', 'failures', or
            'flakes') that this attempt should be presented under
        """
        del task_step_presentation, kwargs  # Unused.
        show_failures_in_red = True

        # The 'passes' category includes all attempts of all tasks that
        # eventually passed, so it includes some failures. Show those in
        # green so people don't get confused and think the overall task
        # failed.
        # TODO(fxb/36647) after this bug is fixed show these steps in
        # red, but show parent steps of those in green.
        if category in ("passes", "incomplete"):
            show_failures_in_red = False

        attempt_status = "fail"
        if attempt.success:
            if attempt.has_flakes:
                attempt_status = "flake"
            else:
                attempt_status = "pass"
        name = f"{attempt.name} ({attempt_status})"
        with self._api.step.nest(name) as presentation:
            if show_failures_in_red and (not attempt.success or attempt.has_flakes):
                if attempt.has_infra_failures:
                    presentation.status = self._api.step.INFRA_FAILURE
                else:
                    presentation.status = self._api.step.FAILURE
                for log, data in sorted(attempt.logs.items()):
                    presentation.logs[log] = data

            if (
                attempt.result
                and attempt.result.started_ts
                and attempt.result.completed_ts
            ):
                # The `duration_secs` Swarming output field doesn't include the
                # time spent downloading/uploading CAS inputs/outputs, which we
                # sometimes care about. We can get that by comparing the
                # completed and started times of the task.
                presentation.step_text = nice_duration(
                    attempt.result.completed_ts - attempt.result.started_ts
                )

            presentation.links["swarming task"] = attempt.task_ui_link
            if attempt.task_outputs_link:
                presentation.links["task outputs"] = attempt.task_outputs_link
            if attempt.bot_ui_link:
                presentation.links[f"bot {attempt.bot_id}"] = attempt.bot_ui_link
            if attempt.controller_logs_link:
                presentation.links["controller logs"] = attempt.controller_logs_link

            if attempt.test_results and attempt.test_results.snapshot_url:
                presentation.links["view snapshot in fsv"] = (
                    f"http://go/fsv?from={self._api.url.quote(attempt.test_results.snapshot_url)}"
                )

            if attempt.failure_reason:
                presentation.step_summary_text = attempt.failure_reason

            if attempt.test_results:
                attempt.test_results.present_tests(
                    show_failures_in_red=show_failures_in_red
                )


@dataclass
class TestingMetrics:
    """Aggregated test outcomes and metadata across all test tasks in a build."""

    task_ids: list[str] = field(default_factory=list)
    failed_tests: list[str] = field(default_factory=list)
    failed_tests_no_tefmo: list[str] = field(default_factory=list)
    fatal_failure_modes: dict[str, list[str]] = field(default_factory=dict)
    failure_modes: dict[str, Any] = field(default_factory=dict)
    has_infra_failures: bool = False
    shard_to_failed_tests: dict[str, list[str]] = field(default_factory=dict)
    successful_results: list[FuchsiaTestResults] = field(default_factory=list)
    exonerated_results: list[FuchsiaTestResults] = field(default_factory=list)
    exonerated_tests: list[str] = field(default_factory=list)
    shards_with_tefmocheck_failures: list[str] = field(default_factory=list)
    shards_with_mass_failures: list[str] = field(default_factory=list)


class TestingApi(recipe_api.RecipeApi):
    """API for running tests and processing test results."""

    m: DEPS
    test_api: TEST_API

    FuchsiaTestResults = FuchsiaTestResults

    TEST_SUMMARY_JSON = TEST_SUMMARY_JSON
    TEST_CATEGORY_CAS_DIGEST_PROPERTY = TEST_CATEGORY_CAS_DIGEST_PROPERTY

    def __init__(self, props: InputProperties, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Keep track of how many tests have failed in the current build, so we
        # can avoid presenting more than MAX_FAILING_TESTS_PER_BUILD tests.
        self._build_failed_test_count = 0
        self._configured_exoneration_mode = props.exoneration_mode
        self._enable_exoneration = True
        self._resultdb_sources: resultdb_common_pb2.Sources | None = None
        self._max_exonerated_tests = (
            props.max_exonerated_tests
            if props.max_exonerated_tests > 0
            else DEFAULT_MAX_EXONERATED_TESTS
        )

    def _exoneration_mode(self) -> ExonerationMode.ValueType:
        """Returns the effective exoneration mode for the current build."""
        if (
            not self.m.buildbucket_util.is_tryjob
            or not self._enable_exoneration
            or not self._resultdb_sources
            or not self._resultdb_sources.HasField("gitiles_commit")
            or self._resultdb_sources.gitiles_commit.ref
            not in ("refs/heads/main", "refs/heads/master")
            # Dirty sources don't list every change applied to the checkout,
            # so LUCI Analysis can't exclude all of their results.
            or self._resultdb_sources.is_dirty
        ):
            return ExonerationMode.OFF
        return self._configured_exoneration_mode

    def shard_name_from_task(self, shard_name: str) -> str:
        """Removes builder/bucket suffix from task name to get the shard name.

        This suffix is not meant to be shown on Buildbucket UI, only
        for providing extra information on the swarming UI.
        """
        return shard_name.split("|")[0].strip()

    def shard_is_multiplied(self, shard_name: str) -> bool:
        """Returns whether the shard was created by a test multiplier."""
        return shard_name.startswith("multiplied:")

    def extract_test_results(
        self, step_name: str, task_result: swarming_api.TaskResult
    ) -> Path:
        """Extracts test results from task_result.

        Moves test results from the task_result's outputs into a new
        directory. We do this because we later want to be able to archive
        everything in the swarming task result's outputs, but we don't want
        to archive most of the test result files.

        Args:
            step_name (str): The name of the step.
            task_result (api.swarming.TaskResult): The task result from which to extract
                the test results.

        Returns:
            The Path to the directory into which test results were extracted.
        """
        # Use a directory that doesn't yet exist so that `api.file.move()`
        # moves the source directory to the location of this directory, instead
        # of *into* this directory.
        test_results_dir = self.m.path.mkdtemp(task_result.id).joinpath("test_results")

        # The outputs should be in TEST_RESULTS_DIR_NAME.
        test_results_path = None
        for relative_path in sorted(task_result.outputs.keys()):
            if relative_path.startswith(
                self.m.testing_requests.TEST_RESULTS_DIR_NAME + "/"
            ):
                assert task_result.output_dir is not None
                test_results_path = str(
                    task_result.output_dir.joinpath(
                        self.m.testing_requests.TEST_RESULTS_DIR_NAME
                    )
                )
                break

        # If the swarming task failed, there may not be any test results.
        if test_results_path is None and not task_result.success:
            self.m.file.ensure_directory("create test results dir", test_results_dir)
            return test_results_dir

        assert test_results_path, (
            f"test results not found amongst outputs of task {task_result.name}: {task_result.outputs}"
        )
        self.m.file.move(step_name, source=test_results_path, dest=test_results_dir)

        # This is only needed for the recipe tests. file.listdir() doesn't mock the
        # existence of the paths it returns, so we must add it separately.
        # We add summary_path because we check for its existence in
        # FuchsiaTestResults._parse_summary().
        summary_path = test_results_dir / TEST_SUMMARY_JSON
        outputs = self.m.file.listdir("get extracted files", test_results_dir)
        if summary_path in outputs:
            self.m.path.mock_add_paths(summary_path)
        return test_results_dir

    def run_test_tasks(
        self,
        *,
        debug_symbol_url: str,
        max_attempts: int,
        orchestration_inputs: TestOrchestrationInputs,
        gcs_bucket: str | None,
        upload_to_catapult: bool,
        runs_per_shard: int = 1,
        retry_task_on_test_failure: bool = False,
        abort_early_if_failed: bool = True,
        resultdb_sources: resultdb_common_pb2.Sources | None = None,
        enable_exoneration: bool = True,
    ) -> list[swarming_retry_api.TaskTracker]:
        """Tests a Fuchsia build by sharding.

        Expects the build and artifacts to be at the same place they were at
        the end of the build.

        Args:
            debug_symbol_url (str): A GCS URL hosting debug symbols.
            max_attempts (int): Maximum number of attempts before marking a
                shard as failed.
            orchestration_inputs (TestOrchestrationInputs): Build artifacts
                needed for testing.
            gcs_bucket (str | None): GCS bucket for uploading snapshot
                artifacts, or None for local builds.
            upload_to_catapult (bool): Whether to upload performance results to
                Catapult.
            runs_per_shard (int): Number of times to run each shard.
            retry_task_on_test_failure (bool): Retry tasks on all test
                failures. If false, retry whole tasks on tefmocheck failures
                but not on regular test failures.
            abort_early_if_failed (bool): Abort early if affected shards fail.
            resultdb_sources (resultdb_common_pb2.Sources | None): ResultDB
                commit and changelist sources for test stability exoneration.
            enable_exoneration (bool): Whether presubmit test exoneration is
                allowed for this test run.

        Returns:
            A list of swarming_retry.TaskTrackers representing the test tasks.
        """

        self._resultdb_sources = resultdb_sources
        self._enable_exoneration = enable_exoneration
        # If no shards have been provided, then we have successfully run the empty
        # set of tests.
        if not orchestration_inputs.task_requests:
            self.m.step.empty("no tests to run")
            return []
        stop_on_failure_shards = (
            {
                shard.name
                for shard in orchestration_inputs.shards
                if any(
                    t.get("run_algorithm") == "STOP_ON_FAILURE"
                    for t in (shard.tests or ())
                )
            }
            if self._exoneration_mode() != ExonerationMode.OFF
            else set()
        )
        tasks = []
        for task_request in orchestration_inputs.task_requests:
            shard_name = self.shard_name_from_task(task_request.name)
            tasks.append(
                Task(
                    request=task_request,
                    api=self.m,
                    orchestration_inputs=orchestration_inputs,
                    debug_symbol_url=debug_symbol_url,
                    retry_task_on_test_failure=retry_task_on_test_failure,
                    abort_early_if_failed=(
                        abort_early_if_failed
                        and task_request.name.startswith("affected:")
                    ),
                    upload_to_catapult=upload_to_catapult,
                    gcs_bucket=gcs_bucket,
                    skip_exoneration=(
                        runs_per_shard > 1
                        or self.shard_is_multiplied(shard_name)
                        or shard_name in stop_on_failure_shards
                    ),
                )
            )
        tasks = self.m.swarming_retry.run_tasks(
            tasks=tasks,
            collect_output_dir=self.m.path.mkdtemp("swarming"),
            max_attempts=max_attempts,
            run_count=runs_per_shard,
        )
        self.m.swarming_retry.present_tasks(tasks=tasks)
        return tasks

    def testing_metrics(
        self,
        tasks: Sequence[swarming_retry_api.TaskTracker],
        *,
        prior_exonerated_tests: Sequence[str] = (),
        skipped_shard_tests: Iterable[str] = (),
    ) -> TestingMetrics:
        """Aggregates test outcomes across all shards and records exoneration metrics."""
        failed_tests = []
        failed_tests_no_tefmo = []
        fatal_failure_modes: dict[str, list[str]] = collections.defaultdict(list)
        failed_tasks = [t for t in tasks if t.failed]
        # Across independent shards on separate bots, an infra failure on one
        # shard cannot have caused a confirmed test regression on another shard.
        # Mark the overall build as INFRA_FAILURE only when every failed shard is
        # an infra failure so LUCI CV does not waste full build retries on builds
        # that already have a confirmed test failure.
        has_infra_failures = bool(failed_tasks) and all(
            t.is_infra_failure for t in failed_tasks
        )
        shard_to_failed_tests = {}
        successful_results = []
        exonerated_results = []
        exoneration_mode = self._exoneration_mode()
        exoneration_candidates = []
        exoneration_errors: dict[str, str] = {}
        all_failures_exonerated = True
        aborted_early = False
        task_ids = []
        executed_tests: set[str] = set()
        shards_with_tefmocheck_failures = set()
        shards_with_mass_failures = set()
        shard_primary_results: dict[str, FuchsiaTestResults] = {}
        for task in tasks:
            primary_attempt = task.attempts[-1] if task.attempts else None
            if task.failed:
                shard_to_failed_tests[task.name] = []
                # Select the last attempt matching the shard's overall failure
                # classification so an earlier infra or non-infra failure aligns
                # with TaskTracker.is_infra_failure regardless of attempt order.
                last_failed_attempt = _primary_failed_attempt(task)
                primary_attempt = last_failed_attempt
                # Even if tefmocheck tagged every test in summary.json as a
                # dry-run candidate, a task-level Swarming failure (where
                # result.success is False, e.g. a non-zero harness exit or
                # timeout) or a fatal failure_mode would still fail the build in
                # active mode.
                attempt_would_exonerate = (
                    exoneration_mode == ExonerationMode.DRY_RUN
                    and last_failed_attempt.result
                    and last_failed_attempt.result.success
                    and last_failed_attempt.test_results
                    and not last_failed_attempt.test_results.has_fatal_failure_mode
                    and last_failed_attempt.test_results.failed_tests
                    and len(last_failed_attempt.test_results.dry_run_exonerated_tests)
                    == len(last_failed_attempt.test_results.failed_tests)
                )
                if not attempt_would_exonerate:
                    all_failures_exonerated = False
                if last_failed_attempt.test_results:
                    # Only record tefmocheck failure modes from the primary
                    # failed attempt of a failed task so that in-task flakes
                    # (result == "FLAKY") and failures from earlier attempts
                    # that recovered on retry are ignored.
                    has_legacy_tefmo = any(
                        t.get("is_testing_failure_mode")
                        for t in last_failed_attempt.test_results.failed_tests
                    )
                    if (
                        last_failed_attempt.test_results.fatal_failure_modes
                        or has_legacy_tefmo
                    ):
                        shards_with_tefmocheck_failures.add(task.name)
                    failed_tests.extend(
                        t["name"] for t in last_failed_attempt.test_results.failed_tests
                    )
                    shard_failed_tests_no_tefmo = [
                        t["name"]
                        for t in last_failed_attempt.test_results.real_failed_tests
                    ]
                    shard_to_failed_tests[task.name] = sorted(
                        set(shard_failed_tests_no_tefmo)
                    )
                    if last_failed_attempt.test_results.has_mass_test_failure:
                        shards_with_mass_failures.add(task.name)
                    failed_tests_no_tefmo.extend(shard_failed_tests_no_tefmo)

                    for (
                        category,
                        names,
                    ) in last_failed_attempt.test_results.fatal_failure_modes.items():
                        fatal_failure_modes[category].extend(names)
            elif not task.success:
                # Tasks still in progress when the build aborts early never
                # finished running, so we cannot know whether the full build
                # would have passed with exoneration.
                aborted_early = True
                all_failures_exonerated = False
            if primary_attempt and primary_attempt.test_results:
                shard_primary_results[task.name] = primary_attempt.test_results
                executed_tests.update(
                    primary_attempt.test_results.distinct_executed_tests
                )
                if exoneration_mode == ExonerationMode.DRY_RUN:
                    exoneration_candidates.extend(
                        t["name"]
                        for t in primary_attempt.test_results.dry_run_exonerated_tests
                    )
                elif exoneration_mode == ExonerationMode.ACTIVE:
                    exoneration_candidates.extend(
                        t["name"] for t in primary_attempt.test_results.exonerated_tests
                    )
            for attempt in task.attempts:
                task_ids.append(attempt.task_id)
                if attempt.test_results and attempt.test_results.exoneration_error:
                    exoneration_errors[task.name] = (
                        attempt.test_results.exoneration_error
                    )
                if attempt.success:
                    assert attempt.test_results, (
                        f"no results for task {attempt.task_id}"
                    )
                    successful_results.append(attempt.test_results)
                elif attempt.exonerated:
                    assert attempt.test_results, (
                        f"no results for task {attempt.task_id}"
                    )
                    exonerated_results.append(attempt.test_results)

        exonerated_tests = []
        if exoneration_mode != ExonerationMode.OFF:
            if exoneration_mode == ExonerationMode.ACTIVE and prior_exonerated_tests:
                # Retain prior exonerations from skipped shards or tests skipped
                # within a filtered shard, while dropping tests that ran fresh
                # without exoneration on this retry.
                skipped_test_names = set(skipped_shard_tests)
                exoneration_candidates.extend(
                    t
                    for t in prior_exonerated_tests
                    if t in skipped_test_names or t not in executed_tests
                )
            candidate_names = sorted(set(exoneration_candidates))
            cap_exceeded = len(candidate_names) > self._max_exonerated_tests
            if exoneration_mode == ExonerationMode.ACTIVE:
                exonerated_tests = candidate_names
                if cap_exceeded:
                    for task_name, results in shard_primary_results.items():
                        shard_exonerated = [t["name"] for t in results.exonerated_tests]
                        if shard_exonerated:
                            shard_to_failed_tests[task_name] = sorted(
                                set(shard_to_failed_tests.get(task_name, []))
                                | set(shard_exonerated)
                            )
            mode_name = ExonerationMode.Name(exoneration_mode).lower()
            step = self.m.step.empty("record exoneration metrics")
            summary_prop: dict[str, Any] = {
                "mode": mode_name,
                "candidate_tests": candidate_names,
                "candidate_count": len(candidate_names),
                "cap_exceeded": cap_exceeded,
                "aborted_early": aborted_early,
                "would_exonerate_build": (
                    bool(candidate_names)
                    and all_failures_exonerated
                    and not cap_exceeded
                ),
            }
            if exoneration_errors:
                step.presentation.status = self.m.step.WARNING
                step.presentation.logs["exoneration_errors"] = self.m.json.dumps(
                    exoneration_errors, indent=2
                )
                summary_prop["error_shards"] = sorted(exoneration_errors.keys())
            step.presentation.properties[EXONERATION_SUMMARY_PROPERTY] = summary_prop

        return TestingMetrics(
            task_ids=task_ids,
            failed_tests=failed_tests,
            failed_tests_no_tefmo=failed_tests_no_tefmo,
            fatal_failure_modes=dict(fatal_failure_modes),
            failure_modes=self._aggregate_failure_modes(tasks),
            has_infra_failures=has_infra_failures,
            shard_to_failed_tests=shard_to_failed_tests,
            successful_results=successful_results,
            exonerated_results=exonerated_results,
            exonerated_tests=exonerated_tests,
            shards_with_tefmocheck_failures=sorted(shards_with_tefmocheck_failures),
            shards_with_mass_failures=sorted(shards_with_mass_failures),
        )

    def raise_failures(self, testing_metrics: TestingMetrics) -> None:
        """Raises StepFailure or InfraFailure if tests failed or exceeded exoneration limits."""
        # Present up to 10 items per section and show a count of the rest. But
        # if there are 11-15 items, still show all of them because it's not
        # worth saving lines by hiding only a couple items.
        max_tests_to_present = 15
        min_tests_to_hide = 5

        exoneration_cap_msg = ""
        if (
            self._exoneration_mode() == ExonerationMode.ACTIVE
            and len(testing_metrics.exonerated_tests) > self._max_exonerated_tests
        ):
            exonerated = testing_metrics.exonerated_tests
            shown = (
                exonerated[: max_tests_to_present - min_tests_to_hide]
                if len(exonerated) > max_tests_to_present
                else exonerated
            )
            remaining = len(exonerated) - len(shown)
            formatted_tests = ", ".join(
                [f"`{t}`" for t in shown]
                + ([f"({remaining} more)"] if remaining > 0 else [])
            )
            exoneration_cap_msg = (
                f"{pluralize('test', exonerated)} exonerated in ResultDB "
                f"(exceeds max_exonerated_tests={self._max_exonerated_tests}): "
                f"{formatted_tests}"
            )

        if (
            not testing_metrics.failed_tests
            and not testing_metrics.fatal_failure_modes
            and not exoneration_cap_msg
        ):
            if testing_metrics.shard_to_failed_tests:
                raise self.m.step.StepFailure(
                    f"failed to process test results for {pluralize('task', len(testing_metrics.shard_to_failed_tests))}: {', '.join(sorted(testing_metrics.shard_to_failed_tests.keys()))}"
                )
            return

        def _test_description(test_name: str, count: int) -> str:
            return f"`{test_name}`" + (f" ({count} failures)" if count > 1 else "")

        def _format_counted_items(header: str, counts: Mapping[str, int]) -> list[str]:
            if len(counts) == 1:
                name, count = next(iter(counts.items()))
                return [f"{header} {_test_description(name, count)}"]
            lines = [header, ""]
            items_to_present = (
                max_tests_to_present - min_tests_to_hide
                if len(counts) > max_tests_to_present
                else len(counts)
            )
            for name, count in sorted(counts.items())[:items_to_present]:
                lines.append(f"- {_test_description(name, count)}")
            hidden = len(counts) - items_to_present
            if hidden > 0:
                lines.append(f"- ({int(hidden)} more)")
            return lines

        error_lines: list[str] = []

        def _append_section(
            singular: str, items: Sequence[str], suffix: str = ":"
        ) -> None:
            if not items:
                return
            if error_lines:
                error_lines.append("")
            counts = collections.Counter(items)
            header = f"{pluralize(singular, counts)}{suffix}"
            error_lines.extend(_format_counted_items(header, counts))

        _append_section(
            "infrastructure failure",
            testing_metrics.fatal_failure_modes.get(FAILURE_MODE_CATEGORY_INFRA, ()),
        )
        _append_section(
            "task or system failure",
            testing_metrics.fatal_failure_modes.get(
                FAILURE_MODE_CATEGORY_TASK_OR_SYSTEM, ()
            ),
        )
        _append_section(
            "test",
            testing_metrics.failed_tests,
            suffix=" failed:",
        )

        if exoneration_cap_msg:
            error_lines.extend(
                ["", exoneration_cap_msg] if error_lines else [exoneration_cap_msg]
            )

        if testing_metrics.has_infra_failures:
            raise self.m.step.InfraFailure("\n".join(error_lines))

        raise self.m.step.StepFailure("\n".join(error_lines))

    def passed_test_msg(
        self,
        results: Sequence[FuchsiaTestResults],
        tasks: Sequence[swarming_retry_api.TaskTracker],
    ) -> str:
        """Returns a summary of passed and flaky tests for a list of FuchsiaTestResults.

        Assumes that all tests passed.
        """
        passed_count = 0
        for result in results:
            passed_count += len(result.distinct_passed_tests)

        flaked_test_names = set()
        for task in tasks:
            task_succeeded_or_exonerated = any(
                attempt.success or attempt.exonerated for attempt in task.attempts
            )
            for attempt in task.attempts:
                if attempt.test_results:
                    flaked_test_names.update(
                        t["name"] for t in attempt.test_results.flaked_tests
                    )
                    # When a task succeeds overall, any failures in prior attempts
                    # represent tests that flaked across attempts, unless all
                    # previous failures for that test were precluded.
                    if task_succeeded_or_exonerated and not (
                        attempt.success or attempt.exonerated
                    ):
                        failed_tests_by_name = collections.defaultdict(list)
                        for t in attempt.test_results.failed_tests:
                            failed_tests_by_name[t["name"]].append(t)
                        for name, tests in failed_tests_by_name.items():
                            if not attempt.test_results._all_precluded(tests):
                                flaked_test_names.add(name)
        flaked_count = len(flaked_test_names)
        flakes_msg = ""

        skipped_count = 0
        for result in results:
            skipped_count += len(result.skipped_tests)
        skipped_msg = ""

        exonerated_names = []
        for result in results:
            exonerated_names.extend(t["name"] for t in result.exonerated_tests)
        exonerated_msg = ""

        if flaked_count > 0:
            flakes_msg = f", {pluralize('test', flaked_count)} flaked"
        if skipped_count > 0:
            skipped_msg = f", {pluralize('test', skipped_count)} skipped"
        if exonerated_names:
            unique_exonerated = sorted(set(exonerated_names))
            exonerated_msg = (
                f", {pluralize('test', len(unique_exonerated))} exonerated"
                f" ({', '.join(unique_exonerated)})"
            )
        return f"{pluralize('test', passed_count)} passed{flakes_msg}{skipped_msg}{exonerated_msg}."

    def test_results_from_skipped_shards(
        self, shards: Sequence[Shard]
    ) -> list[FuchsiaTestResults]:
        """Converts the given set of skipped shards to a set of test results.

        Args:
            shards (list(orchestration_inputs.SkippedShard)): The list of skipped shards.

        Returns:
            A list of FuchsiaTestResults.
        """
        return [
            FuchsiaTestResults.from_skipped_shard(self.m, shard) for shard in shards
        ]

    def display_performance_results(
        self,
        perfcompare_tool_dir: Path,
        results_without_cl: Sequence[FuchsiaTestResults] | None,
        results_with_cl: Sequence[FuchsiaTestResults],
        runs_per_shard: int,
    ) -> None:
        has_perf_results = results_without_cl or any(
            r.perf_files for r in results_with_cl
        )
        if not has_perf_results:
            self.m.step.empty("no perf test results produced")
            return

        dest_dir = self.m.path.cleanup_dir / "perf_dataset"
        with_cl_dir = dest_dir / "with_cl"
        without_cl_dir = dest_dir / "without_cl"
        if results_without_cl:
            dir_to_upload = dest_dir
            dirs_to_display = [without_cl_dir, with_cl_dir]
            property_name = "perfcompare_dataset_digest"
            display_step_name = "compare perf test results without and with CL"
        else:
            dir_to_upload = with_cl_dir
            dirs_to_display = [with_cl_dir]
            property_name = "perf_dataset_digest"
            display_step_name = "summary of perf test results"

        with self.m.step.nest(
            "aggregate task outputs into single directory"
        ) as presentation:
            self.m.file.ensure_directory("make directory", dest_dir)
            if results_without_cl:
                with self.m.step.nest('convert results for "without_cl" revision'):
                    self._coalesce_multi_boot_dataset(
                        without_cl_dir, results_without_cl
                    )
            with self.m.step.nest('convert results for "with_cl" revision'):
                self._coalesce_multi_boot_dataset(with_cl_dir, results_with_cl)
            # Upload the with/without-CL dataset to CAS so that it can be
            # easily downloaded for further analysis.  The cost of this should be
            # low because CAS uses share-by-hash (it is content-addressed) and
            # the individual files already came from CAS. We set the log level to
            # `info` because the default `debug` level prints logs for every file in
            # the tree which can be extremely large (especially if there are
            # multiplied runs) and cause the build to crash.
            dataset_hash = self.m.cas_util.upload(dir_to_upload, log_level="info")
            presentation.properties[property_name] = dataset_hash
            # Consumers also need to know *which* CAS instance the dataset is
            # stored on.
            presentation.properties["cas_instance"] = self.m.cas.instance

        has_multiplied_tests = any(
            self.shard_is_multiplied(test_results.shard_name)
            for test_results in results_with_cl
        )
        # "--expected_sample_size" causes the following invocation to check
        # that we don't get more instances of a performance metric in the
        # results than expected.  We disable that check if any tests are
        # multiplied, because that can cause performance tests to get run more
        # times.  This is a fix for b/477975823.
        sample_size_arg_list = (
            []
            if has_multiplied_tests
            else ["--expected_sample_size=%d" % runs_per_shard]
        )

        self.m.step(
            display_step_name,
            [
                # Use vpython for running perfcompare.py, so that perfcompare's
                # .vpython file gets used for specifying Python and library
                # versions.
                "vpython3",
                perfcompare_tool_dir / "perfcompare.py",
                "compare_perf",
            ]
            + sample_size_arg_list
            + dirs_to_display,
        )

    def _aggregate_failure_modes(
        self, tasks: Sequence[swarming_retry_api.TaskTracker]
    ) -> dict[str, Any]:
        """Aggregates check failures and flakes across all tasks and attempts."""

        @dataclass
        class _CheckAggregation:
            occurrences: list[dict[str, Any]] = field(default_factory=list)
            category: str = ""
            infra: dict[str, Any] | None = None
            sample_failure_message: str = ""

            def to_dict(self) -> dict[str, Any]:
                result: dict[str, Any] = {
                    "occurrences": sorted(
                        self.occurrences,
                        key=lambda o: (o["shard"], o["attempt"]),
                    )
                }
                if self.category:
                    result["category"] = self.category
                if self.infra is not None:
                    result["infra"] = self.infra
                if self.sample_failure_message:
                    result["sample_failure_message"] = self.sample_failure_message
                return result

        failures: dict[str, _CheckAggregation] = collections.defaultdict(
            _CheckAggregation
        )
        flakes: dict[str, _CheckAggregation] = collections.defaultdict(
            _CheckAggregation
        )

        def _record_check(
            agg_map: dict[str, _CheckAggregation],
            entry: Mapping[str, Any],
            shard_name: str,
            attempt_idx: int,
            shard_failed: bool,
            primary: bool | None = None,
        ) -> None:
            name = (entry.get("name") or "unknown").removeprefix(
                "testing_failure_mode/"
            )
            agg = agg_map[name]
            occurrence: dict[str, Any] = {
                "shard": shard_name,
                "attempt": attempt_idx,
                "shard_failed": shard_failed,
            }
            if primary is not None:
                occurrence["primary"] = primary
            agg.occurrences.append(occurrence)
            if not agg.category and (cat := entry.get("category")):
                agg.category = cat
            if (
                agg.infra is None
                and agg.category == "infra"
                and (infra := entry.get("infra"))
            ):
                agg.infra = dict(infra)
            if not agg.sample_failure_message and (msg := entry.get("failure_message")):
                agg.sample_failure_message = msg.encode("utf-8")[
                    :MAX_SAMPLE_FAILURE_MESSAGE_BYTES
                ].decode("utf-8", errors="ignore")

        for task in tasks:
            primary_attempt = _primary_failed_attempt(task) if task.failed else None
            for attempt_idx, attempt in enumerate(task.attempts):
                if not attempt.test_results:
                    continue
                is_primary = attempt is primary_attempt
                for entry in attempt.test_results.fatal_failure_mode_entries:
                    _record_check(
                        failures,
                        entry,
                        task.name,
                        attempt_idx,
                        shard_failed=task.failed,
                        primary=is_primary,
                    )
                for entry in attempt.test_results.failure_mode_failures:
                    if entry.get("result") == "FLAKY":
                        _record_check(
                            flakes,
                            entry,
                            task.name,
                            attempt_idx,
                            shard_failed=task.failed,
                        )

        result: dict[str, Any] = {}
        if failures:
            result["failures"] = {
                name: failures[name].to_dict() for name in sorted(failures)
            }
        if flakes:
            result["flakes"] = {name: flakes[name].to_dict() for name in sorted(flakes)}

        return result

    def _resultdb_variants(
        self, oi: TestOrchestrationInputs, shard_name: str, env_name: str
    ) -> dict[str, str]:
        """Builds the ResultDB variant key-value map for a test shard."""
        shard = next((s for s in oi.shards if s.name == shard_name), None)
        assert shard is not None, (
            f"shard {shard_name!r} not found in orchestration inputs"
        )
        if shard.targets_fuchsia:
            os_name = "fuchsia"
            cpu = oi.fint_set_metadata.target_arch
        else:
            assert shard.os is not None
            os_name = shard.os.lower()
            cpu = shard.host_cpu
        assert os_name, f"empty os for shard {shard_name!r}"
        assert cpu, f"empty cpu for shard {shard_name!r}"
        variants = {
            "builder": self.m.buildbucket.build.builder.builder,
            "build_type": oi.fint_set_metadata.compilation_mode,
            "board": oi.fint_set_metadata.board,
            "product": oi.fint_set_metadata.product,
            "test_environment": env_name,
            "cpu": cpu,
            "os": os_name,
        }
        if self.m.buildbucket_util.is_dev_environment:
            variants["dev_builder"] = "true"
        return variants

    def _exoneration_config(
        self,
        oi: TestOrchestrationInputs,
        shard_name: str,
        env_name: str,
    ) -> dict[str, Any] | None:
        """Builds the JSON config for tefmocheck stability exoneration, or None if disabled."""
        mode = self._exoneration_mode()
        if mode == ExonerationMode.OFF:
            return None

        assert self._resultdb_sources is not None
        gc = self._resultdb_sources.gitiles_commit
        return {
            "dry_run": mode == ExonerationMode.DRY_RUN,
            "max_exonerated_tests": self._max_exonerated_tests,
            "project": self.m.buildbucket.build.builder.project,
            "luci_analysis_host": LUCI_ANALYSIS_HOST,
            "variant": self._resultdb_variants(oi, shard_name, env_name),
            "gitiles_commit": {
                "host": gc.host,
                "project": gc.project,
                "ref": gc.ref,
                "commit_hash": gc.commit_hash,
                "position": gc.position,
            },
            "changelists": [
                {
                    "host": c.host,
                    "project": c.project,
                    "change": c.change,
                    "patchset": c.patchset,
                }
                for c in self._resultdb_sources.changelists
            ],
        }

    def _coalesce_multi_boot_dataset(
        self,
        dest_dir: Path,
        all_results: Iterable[FuchsiaTestResults],
    ) -> None:
        """Convert test results into the directory layout accepted by the
        perfcompare.py tool for a multi-boot dataset.
        """
        by_boot_dir = dest_dir / "by_boot"
        self.m.file.ensure_directory("make results directory", by_boot_dir)
        tree = self.m.cipd_util.hardlink_tree(by_boot_dir)
        for boot_idx, test_results in enumerate(all_results):
            boot_dir = by_boot_dir / f"boot{boot_idx:06}"
            for rel_path in test_results.perf_files:
                assert isinstance(test_results.results_dir, Path)
                tree.register_link(
                    test_results.results_dir / rel_path,
                    boot_dir / rel_path,
                )
        tree.create_links("copy perf test results")
