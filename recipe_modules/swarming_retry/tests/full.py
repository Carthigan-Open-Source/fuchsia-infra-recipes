# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.swarming_retry.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import swarming_retry as swarming_retry_module
from RECIPE_MODULES.fuchsia.swarming_retry import api as swarming_retry_api
from RECIPE_MODULES.recipe_engine import (
    properties as properties_module,
    step as step_module,
    swarming as swarming_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    step: step_module.API
    swarming: swarming_module.API
    swarming_retry: swarming_retry_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    swarming_retry: swarming_retry_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    bool full = 1;
    int32 run_count = 2;
    string task_type = 3;
    int32 max_attempts = 4;
    int32 last_task_max_attempts = 5;
    bool abort_early = 6;
}
"""

PROPERTIES = InputProperties


class Task(swarming_retry_module.API.Task):
    """Required subclass for testing swarming_retry.

    Defined inside a function because base class is inside api object.
    """

    def __init__(self, initial_task_id: int | str, *args: Any, **kwargs: Any) -> None:
        """Construct a Task object.

        Args:
          initial_task_id (int or str): integer decimal value (since this needs
            to be incremented but is then used as a str later this method
            accepts both int and str types to minimize confusion, so long as
            int(initial_task_id) works)
        """

        abort_early = kwargs.pop("abort_early", False)
        super().__init__(*args, **kwargs)
        self._next_task_id = int(initial_task_id)
        self.abort_early_if_failed = abort_early

    def launch(self, priority_boost_amount: int) -> swarming_retry_api.Attempt:
        del priority_boost_amount  # Unused.
        kwargs = {
            "task_id": str(self._next_task_id),
        }

        self._next_task_id += 1

        # This looks funny but it's needed to ensure coverage of
        # Attempt.task_ui_link.
        if self._next_task_id % 2 == 0:
            kwargs["host"] = "testhost"
        else:
            kwargs["task_ui_link"] = f"https://testhost/task?id={kwargs['task_id']}"

        attempt = self._api.swarming_retry.Attempt(**kwargs)
        self._api.step.empty(f"launch {self.name}", step_text=attempt.task_id)
        return attempt


class FlakeTask(Task):
    def process_result(self, attempt: swarming_retry_api.Attempt) -> None:
        attempt.has_flakes = True


class InternalFailureTask(Task):
    def process_result(self, attempt: swarming_retry_api.Attempt) -> None:
        attempt.failure_reason = "internal failure"


class RaisingTask(Task):
    def process_result(self, attempt: swarming_retry_api.Attempt) -> None:
        del attempt  # Unused.
        self._api.step.empty("failing step", status=self._api.step.FAILURE)


class InfraFailureTask(Task):
    def process_result(self, attempt: swarming_retry_api.Attempt) -> None:
        attempt.has_infra_failures = True


class TriggeredTask(swarming_retry_module.API.TriggeredTask):
    def __init__(
        self, api: Any, name: str, initial_task_id: int | str, **kwargs: Any
    ) -> None:
        del initial_task_id  # Unused.

        dimensions = {
            "pool": "pool",
            "device_type": "device_type",
        }

        request = api.swarming.task_request().with_name(name)
        request = request.with_slice(0, request[0].with_dimensions(**dimensions))

        super().__init__(request, api, **kwargs)


def RunSteps(api: DEPS, props: InputProperties) -> None:
    task_type = props.task_type or "test"
    max_attempts = props.max_attempts or 2
    run_count = props.run_count or 1

    task_types = {
        "test": Task,
        "flake_task": FlakeTask,
        "internal_failure": InternalFailureTask,
        "raising": RaisingTask,
        "triggered": TriggeredTask,
        "infra_failure": InfraFailureTask,
    }

    _create_task = task_types[task_type]

    if props.full:
        tasks = [
            _create_task(api=api, name="pass", initial_task_id=100),
            _create_task(api=api, name="flake", initial_task_id=200),
            _create_task(api=api, name="fail", initial_task_id=300),
            _create_task(api=api, name="pass_long", initial_task_id=400),
            _create_task(api=api, name="flake_long", initial_task_id=500),
            _create_task(api=api, name="fail_long", initial_task_id=600),
        ]

    else:
        tasks = [_create_task(api=api, name="task", initial_task_id=100)]

    if props.abort_early:
        tasks.append(
            _create_task(
                api=api,
                name="abort_early_task",
                initial_task_id=700,
                abort_early=True,
            )
        )

    if props.last_task_max_attempts:
        tasks[-1].max_attempts = props.last_task_max_attempts

    api.swarming_retry.run_and_present_tasks(
        tasks, max_attempts=max_attempts, run_count=run_count
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    test_api = api.swarming_retry

    yield (
        api.test("full_test", status="FAILURE")
        + api.properties(InputProperties(full=True))
        + test_api.collect_data(
            [
                test_api.passed_task("pass", 100),
                test_api.failed_task("flake", 200),
                test_api.failed_task("fail", 300),
            ],
            iteration=0,
        )
        + test_api.collect_data(
            [test_api.passed_task("flake", 201), test_api.failed_task("fail", 301)],
            iteration=1,
        )
        +
        # `fail` task failed max times so remaining long tasks should only be run
        # once.
        test_api.collect_data(
            [
                test_api.incomplete_task("pass_long", 400),
                test_api.incomplete_task("flake_long", 500),
                test_api.incomplete_task("fail_long", 600),
            ],
            iteration=2,
        )
        + test_api.collect_data([], iteration=3)
        + test_api.collect_data([test_api.passed_task("pass_long", 400)], iteration=4)
        + test_api.collect_data([test_api.failed_task("flake_long", 500)], iteration=5)
        + test_api.collect_data([test_api.failed_task("fail_long", 600)], iteration=6)
    )

    yield (
        api.test("timeout_then_pass")
        + api.properties(InputProperties(full=False))
        + test_api.collect_data([test_api.timed_out_task("task", 100)])
        + test_api.collect_data([test_api.passed_task("task", 101)], iteration=1)
    )

    yield (
        api.test("internal_failure", status="FAILURE")
        + api.properties(InputProperties(full=False, task_type="internal_failure"))
        + test_api.collect_data([test_api.passed_task("task", 100)], iteration=0)
        + test_api.collect_data([test_api.passed_task("task", 101)], iteration=1)
    )

    yield (
        api.test("raising_process_results", status="FAILURE")
        + api.properties(InputProperties(full=False, task_type="raising"))
        + test_api.collect_data([test_api.passed_task("task", 100)], iteration=0)
        + test_api.collect_data([test_api.passed_task("task", 101)], iteration=1)
    )

    yield (
        api.test("triggered_task")
        + api.properties(InputProperties(full=False, task_type="triggered"))
        + api.swarming_retry.trigger_data("task", 1, iteration=0)
        + test_api.collect_data([test_api.failed_task("task", 1)], iteration=0)
        + api.swarming_retry.trigger_data("task", 2, iteration=1)
        + test_api.collect_data([test_api.passed_task("task", 2)], iteration=1)
    )

    yield (
        api.test("max_attempts_three", status="FAILURE")
        + api.properties(
            InputProperties(full=False, task_type="raising", max_attempts=3)
        )
        + test_api.collect_data([test_api.passed_task("task", 100)], iteration=0)
        + test_api.collect_data([test_api.passed_task("task", 101)], iteration=1)
        + test_api.collect_data([test_api.passed_task("task", 102)], iteration=2)
    )

    yield (
        api.test("last_task_max_attempts_low", status="FAILURE")
        + api.properties(
            InputProperties(
                full=False,
                task_type="raising",
                max_attempts=3,
                last_task_max_attempts=1,
            )
        )
        + test_api.collect_data([test_api.passed_task("task", 100)], iteration=0)
    )

    yield (
        api.test("last_task_max_attempts_high", status="FAILURE")
        + api.properties(
            InputProperties(
                full=False,
                task_type="raising",
                max_attempts=3,
                last_task_max_attempts=5,
            )
        )
        + test_api.collect_data([test_api.passed_task("task", 100)], iteration=0)
        + test_api.collect_data([test_api.passed_task("task", 101)], iteration=1)
        + test_api.collect_data([test_api.passed_task("task", 102)], iteration=2)
        + test_api.collect_data([test_api.passed_task("task", 103)], iteration=3)
        + test_api.collect_data([test_api.passed_task("task", 104)], iteration=4)
    )

    # Test the simple case where there are no failures of the task.
    yield (
        api.test("multirun_without_failures", status="SUCCESS")
        + api.properties(InputProperties(run_count=2, task_type="triggered"))
        # Enforce that both of these task attempt are launched in the first
        # iteration.  (This requires using task_type="triggered".)
        + api.swarming_retry.trigger_data("task", 100, iteration=0, attempt=0)
        + api.swarming_retry.trigger_data("task", 101, iteration=0, attempt=1)
        + test_api.collect_data([test_api.passed_task("task", 100)], iteration=0)
        + test_api.collect_data([test_api.passed_task("task", 101)], iteration=1)
    )

    # Test the case where a task must be retried (multiple times) but
    # eventually passes.
    yield (
        api.test("multirun_retry_overall_pass", status="SUCCESS")
        + api.properties(InputProperties(run_count=2, task_type="triggered"))
        + api.swarming_retry.trigger_data("task", 100, iteration=0, attempt=0)
        + api.swarming_retry.trigger_data("task", 101, iteration=0, attempt=1)
        + test_api.collect_data([test_api.passed_task("task", 100)], iteration=0)
        + test_api.collect_data([test_api.failed_task("task", 101)], iteration=1)
        + api.swarming_retry.trigger_data("task", 102, iteration=2, attempt=2)
        + test_api.collect_data([test_api.failed_task("task", 102)], iteration=2)
        + api.swarming_retry.trigger_data("task", 103, iteration=3, attempt=3)
        + test_api.collect_data([test_api.passed_task("task", 103)], iteration=3)
    )

    # Test the case where a task is retried, but ultimately we do not get
    # enough passes within the max_attempts retry limit.
    yield (
        api.test("multirun_retry_overall_fail", status="FAILURE")
        + api.properties(InputProperties(run_count=2, task_type="triggered"))
        + api.swarming_retry.trigger_data("task", 100, iteration=0, attempt=0)
        + api.swarming_retry.trigger_data("task", 101, iteration=0, attempt=1)
        + test_api.collect_data([test_api.passed_task("task", 100)], iteration=0)
        + test_api.collect_data([test_api.failed_task("task", 101)], iteration=1)
        + api.swarming_retry.trigger_data("task", 102, iteration=2, attempt=2)
        + test_api.collect_data([test_api.failed_task("task", 102)], iteration=2)
        + api.swarming_retry.trigger_data("task", 103, iteration=3, attempt=3)
        + test_api.collect_data([test_api.failed_task("task", 103)], iteration=3)
    )

    # If the last attempt in the list passed but the task failed overall,
    # it should not be treated as passed.
    #
    # Also, if the last attempt in the list completes before other attempts
    # have completed, the task should be treated as in-progress not
    # finished.
    yield (
        api.test("multirun_fail_pass", status="FAILURE")
        + api.properties(
            InputProperties(run_count=2, max_attempts=1, task_type="triggered")
        )
        + api.swarming_retry.trigger_data("task", 100, iteration=0, attempt=0)
        + api.swarming_retry.trigger_data("task", 101, iteration=0, attempt=1)
        # The second attempt passes first.
        + test_api.collect_data([test_api.passed_task("task", 101)], iteration=0)
        + test_api.collect_data([test_api.failed_task("task", 100)], iteration=1)
    )

    # Test that the "no futile retries" strategy is applied: If all of the
    # attempts in the first batch fail, there should be no retries.
    yield (
        api.test("multirun_no_futile_retries", status="FAILURE")
        + api.properties(InputProperties(run_count=2, task_type="triggered"))
        + api.swarming_retry.trigger_data("task", 100, iteration=0, attempt=0)
        + api.swarming_retry.trigger_data("task", 101, iteration=0, attempt=1)
        + test_api.collect_data([test_api.failed_task("task", 100)], iteration=0)
        + test_api.collect_data([test_api.failed_task("task", 101)], iteration=1)
    )

    yield (
        api.test("no_collect_after_failed_abort_early_task", status="FAILURE")
        + api.properties(
            InputProperties(full=True, abort_early=True, task_type="flake_task")
        )
        + test_api.collect_data(
            [
                test_api.failed_task("abort_early_task", 700),
                test_api.passed_task("pass", 100),
                test_api.failed_task("flake", 200),
                test_api.failed_task("fail", 300),
            ],
            iteration=0,
        )
        + test_api.collect_data(
            [test_api.failed_task("abort_early_task", 701)],
            iteration=1,
        )
    )

    yield (
        api.test("infra_failure", status="FAILURE")
        + api.properties(InputProperties(full=False, task_type="infra_failure"))
        + test_api.collect_data([test_api.failed_task("infra_fail", 100)], iteration=0)
        + test_api.collect_data([test_api.failed_task("infra_fail", 101)], iteration=1)
    )
