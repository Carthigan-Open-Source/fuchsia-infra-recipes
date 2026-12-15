# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Tests for push retries and roller timeouts."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.auto_roller.tests.timeout_and_retries import (
    InputProperties,
)

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    git_checkout as git_checkout_module,
)
from RECIPE_MODULES.recipe_engine import raw_io as raw_io_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    git_checkout: git_checkout_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    raw_io: raw_io_module.TEST_API


INLINE_PROPERTIES_PROTO = """
import "recipe_modules/fuchsia/auto_roller/options.proto";

message InputProperties {
  // Remote repository.
  string remote = 1;

  // Options for creating and landing roll CLs.
  recipe_modules.fuchsia.auto_roller.Options roll_options = 2;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult:
    checkout_dir, _ = api.git_checkout(props.remote)
    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=checkout_dir,
        commit_message="hello world!",
    )
    if change:  # For code coverage.
        change.revision  # noqa: B018
    return api.auto_roller.raw_result(change)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    # If a push step fails because the change was already pushed, it should be
    # considered a success.
    yield (
        api.auto_roller.test("retry_push")
        + api.auto_roller.properties()
        + api.step_data("git push", retcode=1)
        + api.step_data(
            "git push (2)",
            stderr=api.raw_io.output_text("push failed (no new changes)"),
            retcode=1,
        )
        + api.auto_roller.success()
        + api.post_check(post_process.StepException, "git push")
        + api.post_check(post_process.MustRun, "git push (2)")
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # Test a failure to roll due to an auto-roller timeout. Sets the
    # execution_timeout to be very close to the poll_interval so only one loop
    # is made. Here, we substitute in mock data that indicates CQ is still
    # running, but since we only try once, we will time out.
    yield (
        api.auto_roller.test("timeout", status="FAILURE", execution_timeout=21)
        + api.auto_roller.properties()
        + api.auto_roller.timeout(iteration=0)
        + api.auto_roller.timeout(iteration=1)
        + api.post_check(post_process.MustRun, "remove Commit-Queue label")
        + api.auto_roller.abandoned_because("auto-roller timeout")
        + api.auto_roller.summary(r"auto-roller timeout")
        + api.post_process(post_process.DropExpectation)
    )

    # Test a successful roll that passes after the final loop executes. We now
    # check status after the last sleep in case the roll passed at the last
    # second. Otherwise this test is setup as fuchsia_timeout above.
    yield (
        api.auto_roller.test("pass_last_second")
        + api.auto_roller.properties()
        + api.auto_roller.timeout(iteration=0)
        + api.auto_roller.success(iteration=1)
        + api.post_check(post_process.MustRun, "check for completion.check if done (1)")
        + api.post_check(post_process.DoesNotRun, "remove Commit-Queue label")
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # Verify that even when a roller has a multi-hour Buildbucket
    # execution_timeout (e.g. for slow dependent trybots), per-edit CL
    # creation, each CQ poll check (independently per iteration), and
    # post-presubmit build summarization all enforce tight deadlines.
    def check_phase_deadlines(check, steps):
        # The gerrit CIPD ensure step stands in for the per-edit CL creation
        # phase because it has no explicit step `timeout=` that would mask the
        # enclosing `luci_context.deadline` in simulation.
        pre_step = steps[
            "ensure infra/tools/luci/gerrit/${platform}"
            ".install infra/tools/luci/gerrit.ensure_installed"
        ]
        poll_step_0 = steps["check for completion.check if done (0).buildbucket.search"]
        poll_step_1 = steps["check for completion.check if done (1).buildbucket.search"]
        summarize_step = steps["builds.buildbucket.search"]
        # Simulated clock starts at 0 and advances 1s per `time.time()` call
        # (`time.sleep()` is a no-op in simulation), so a single upper bound
        # verifies each 15m phase deadline is tight.
        for step in (pre_step, poll_step_0, poll_step_1, summarize_step):
            if check("deadline" in step.luci_context):
                check(step.luci_context["deadline"]["soft_deadline"] <= 16 * 60)
        if (
            "deadline" in poll_step_0.luci_context
            and "deadline" in poll_step_1.luci_context
        ):
            check(
                poll_step_1.luci_context["deadline"]["soft_deadline"]
                > poll_step_0.luci_context["deadline"]["soft_deadline"]
            )

    yield (
        api.auto_roller.test(
            "tight_phase_deadlines_on_long_roller",
            status="FAILURE",
            execution_timeout=22 * 3600,
        )
        + api.auto_roller.properties()
        + api.auto_roller.timeout(iteration=0)
        + api.auto_roller.failure(iteration=1)
        + api.post_check(check_phase_deadlines)
        + api.post_process(post_process.DropExpectation)
    )

    # Verify that the `finally` cleanup block (abandoning the failed CL) still
    # runs with its own timeout budget when a step in the summarize/CC block
    # times out.
    yield (
        api.auto_roller.test("post_presubmit_step_times_out", status="INFRA_FAILURE")
        + api.auto_roller.properties()
        + api.auto_roller.failure()
        + api.step_data("cc", times_out_after=60 * 60)
        + api.post_check(post_process.StepException, "cc")
        + api.auto_roller.abandoned_because("presubmit failed")
        + api.post_process(post_process.DropExpectation)
    )
