# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_test_api

from RECIPE_MODULES.fuchsia.testing_requests.api import TestingRequestsApi


@dataclass
class TestSpec:
    status: str = "PASS"
    is_testing_failure_mode: bool = False
    tags: Sequence[Mapping[str, str]] = ()
    output_dir: str | None = None
    initial_status: str | None = None
    statuses: Sequence[str] = ()


class FuchsiaTestTestApi(recipe_test_api.RecipeTestApi):
    TestSpec = TestSpec

    def task_request_jsonish(self, name: str = "QEMU") -> dict[str, Any]:
        ret = self.m.swarming.example_task_request_jsonish()
        assert "name" in ret
        ret["name"] = name
        tags = {
            TestingRequestsApi.TEST_ENVIRONMENT_TAG_NAME: "env-name",
        }
        ret["tags"] = ["%s:%s" % item for item in tags.items()]
        return ret

    def task_requests_step_data(
        self, task_requests: Sequence[Mapping[str, Any]], step_name: str
    ) -> recipe_test_api.TestData:
        """Returns mock step data for swarming task requests.

        Args:
            task_requests (seq[dict]): Mock task requests produced by a
                a subbuild.
            step_name (str): Name to use for step data.

        Returns:
          RecipeTestApi.step_data for the extract_results step.
        """
        return self.step_data(step_name, self.m.file.read_json(task_requests))

    def task_retry_step_data(
        self,
        task_results: Sequence[dict[str, Any]],
        iteration: int = 0,
        collect_iteration: int = 0,
        attempt: int | None = None,
        step_name_prefix: str = "",
    ) -> recipe_test_api.TestData | None:
        """Returns mock step data for collecting Swarming test tasks.

        Args:
          task_results (seq[StepTestData]): step test data to be used for the
            collect step.
          iteration (int): iteration of swarming_retry. If negative, don't launch.
          collect_iteration (int): iteration to collect results on. If negative,
            there will be no collect step. If 0, it will be equal to the non-negative
            iteration or 0.
          attempt (int or None): index of attempt (if None, swarming_retry will
            make an educated guess)

        Returns:
          RecipeTestApi.step_data for the collect step.
        """
        step_data = None
        if iteration >= 0:
            for task in task_results:
                task["results"]["bot_dimensions"] = [
                    {"key": "controller", "value": ["abcd"]},
                    {"key": "pool", "value": ["fuchsia.tests"]},
                ]
                task["tags"] = [
                    f"{TestingRequestsApi.TEST_ENVIRONMENT_TAG_NAME}:Device_type-arch"
                ]
                results = task["results"]
                launch_step_data = self.m.swarming_retry.trigger_data(
                    name=results["name"],
                    task_id=results["task_id"],
                    attempt=attempt,
                    iteration=iteration,
                    step_name_prefix=step_name_prefix,
                )
                if step_data:
                    step_data += launch_step_data
                else:
                    step_data = launch_step_data

        if collect_iteration >= 0:
            collect_step_data = self.m.swarming_retry.collect_data(
                task_results,
                iteration=max(collect_iteration, iteration),
                step_name_prefix=step_name_prefix,
            )
            if step_data:
                step_data += collect_step_data
            else:
                step_data = collect_step_data

        return step_data

    def test_step_data(
        self,
        base_name: str | None = None,
        failure: bool = False,
        test_status: str | None = None,
        tefmocheck_failure: bool = False,
        shard_name: str | None = None,
        iteration: int = 0,
        tests: Sequence[str] | Mapping[str, TestSpec] | None = None,
        output_dir_contents: Mapping[str, str] | None = None,
        run_count_per_test: int = 1,
        step_name_prefix: str = "",
        extra_output_files: Sequence[str] = (),
        exoneration_error: str | None = None,
        failure_mode: Mapping[str, Any] | None = None,
    ) -> recipe_test_api.TestData:
        """Returns mock step data for test results.

        Args:
          failure (bool): Whether a test failed or not.
          test_status (string): Status to set for each test in summary.json. By
            default, determined based on `failure`.
          tefmocheck_failure (bool): Whether a test failed for a testing_failure_mode.
          shard_name (str): name of the shard for step name
          iteration (int): iteration of launch/collect step for step name
          tests (seq(str) | Mapping[str, TestSpec]): Names of tests to mock, or
            a mapping of test name to `TestSpec`.
          run_count_per_test (int): How many times to present each test in the
            summary.json. This represents the number of times the test was
            attempted. All attempts except the last is a flake.
          extra_output_files (seq(str)): Additional output file paths to include
            in each test's `output_files` in summary.json.
          failure_mode (Mapping[str, Any] | None): Optional top-level
            `failure_mode` summary to populate in `summary.json`.

        Returns:
          RecipeTestApi.step_data for the extract_results step and related steps.
        """
        if test_status is None:
            test_status = "FAIL" if failure else "PASS"

        if base_name is None:
            base_name = (
                step_name_prefix + f"launch/collect.{int(iteration)}.process results"
            )
            if shard_name:
                base_name = f"{base_name}.{shard_name}"
        summary_step_name = base_name + ".tefmocheck"
        extract_step_name = base_name + ".get extracted files"
        if output_dir_contents is None:
            output_dir_contents = self._output_dir_contents(
                test_status=test_status,
                tefmocheck_failure=tefmocheck_failure,
                tests=tests,
                run_count_per_test=run_count_per_test,
                extra_output_files=extra_output_files,
                exoneration_error=exoneration_error,
                failure_mode=failure_mode,
            )
        steps = self.step_data(
            extract_step_name, self.m.file.listdir(output_dir_contents.keys())
        )
        if "summary.json" in output_dir_contents:
            steps += self.step_data(
                summary_step_name,
                self.m.json.output(
                    self.m.json.loads(output_dir_contents["summary.json"])
                ),
            )
        return steps

    def _output_dir_contents(
        self,
        test_status: str,
        tefmocheck_failure: bool,
        tests: Sequence[str] | Mapping[str, TestSpec] | None,
        run_count_per_test: int,
        extra_output_files: Sequence[str] = (),
        exoneration_error: str | None = None,
        failure_mode: Mapping[str, Any] | None = None,
    ) -> dict[str, str]:
        """Returns mock data for the test results directory.

        Returns:
          A map of files in the test results dir to their contents.
        """
        output_dir_contents = {
            "goodbye.txt": "goodbye",
            "benchmark.catapult_json": '["mock_catapult_data"]',
        }
        summary_tests = []
        if tests is None:
            tests = ["hello", "goodbye"]
        if isinstance(tests, Mapping):
            test_specs = list(tests.items())
        else:
            test_specs = [
                (
                    name,
                    TestSpec(
                        status=test_status,
                        is_testing_failure_mode=tefmocheck_failure,
                    ),
                )
                for name in tests
            ]
        for name, spec in test_specs:
            out_dir = spec.output_dir if spec.output_dir is not None else name
            output_file = f"{out_dir}/stdio.txt" if out_dir else "stdio.txt"
            for attempt_index in range(run_count_per_test):
                result = spec.status
                if spec.statuses:
                    result = spec.statuses[attempt_index]
                elif attempt_index + 1 < run_count_per_test:
                    result = spec.initial_status or "FAIL"
                summary_test = {
                    "name": name,
                    "result": result,
                    "output_files": ["syslog.txt", "stdio.txt", *extra_output_files],
                    "is_testing_failure_mode": spec.is_testing_failure_mode,
                    "duration_milliseconds": 1000,
                    "source_label": f"//path/to/{name}:{name}",
                }
                if out_dir:
                    summary_test["output_dir"] = out_dir
                if spec.tags:
                    summary_test["tags"] = list(spec.tags)
                summary_tests.append(summary_test)
            # Use the test name as the mocked contents of the test's output file, for
            # lack of a better option.
            output_dir_contents[output_file] = name

        summary_dict: dict[str, Any] = {
            "tests": summary_tests,
            "outputs": {"goodbye-txt": "goodbye.txt"},
        }
        if exoneration_error:
            summary_dict["exoneration_error"] = exoneration_error
        if failure_mode:
            summary_dict["failure_mode"] = dict(failure_mode)
        output_dir_contents["summary.json"] = self.m.json.dumps(summary_dict)
        return output_dir_contents
