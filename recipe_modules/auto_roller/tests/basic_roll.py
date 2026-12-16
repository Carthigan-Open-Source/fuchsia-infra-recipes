# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Tests for the basic roll flow: pushing, CQ, and submission."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common
from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.auto_roller.tests.basic_roll import InputProperties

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
    # A production roll sets CQ+2 and reports the change on the branch that
    # Gerrit redirected the push to.
    yield (
        api.auto_roller.test("successful_roll", execution_timeout=60 * 60)
        + api.auto_roller.properties(add_gitwatcher_ignore=True)
        + api.step_data(
            "git push",
            stdout=api.raw_io.output_text(
                "remote: Update redirected to refs/for/refs/heads/new-main"
                "%l=Bot-Commit+1,l=Commit-Queue+2."
            ),
        )
        + api.auto_roller.success()
        + api.auto_roller.push_option(r"l=Commit-Queue\+2")
        + api.auto_roller.commit_footer_contains("GitWatcher: ignore")
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(
            r"^Roll succeeded\..*integration~new-main~"
            + api.auto_roller.DEFAULT_CHANGE_ID
        )
        + api.post_process(post_process.DropExpectation)
    )

    # `commit_untracked` stages untracked files, and led builds get a Change-Id
    # that won't collide with production rolls.
    yield (
        api.auto_roller.test("untracked_files__with_led")
        + api.auto_roller.properties(
            commit_untracked=True,
            **{"$recipe_engine/led": {"led_run_id": "led/user_example.com/abc123"}},
        )
        + api.auto_roller.success()
        + api.post_check(
            post_process.StepCommandContains,
            "check for no-op commit: unstaged / ignored files",
            ["--others"],
        )
        + api.post_check(post_process.StepCommandContains, "git add", ["--all"])
        + api.auto_roller.change_id_is_not(
            "calculate Change-Id", api.auto_roller.DEFAULT_CHANGE_ID
        )
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # If there are no changes, exit early without creating a CL.
    yield (
        api.auto_roller.test("noop")
        + api.auto_roller.properties()
        + api.step_data(
            "check for no-op commit: unstaged / ignored files",
            api.raw_io.stream_output_text(""),
        )
        + api.step_data(
            "check for no-op commit: staged files",
            api.raw_io.stream_output_text(""),
        )
        + api.step_data("no changes to roll")
        + api.post_check(post_process.MustRun, "no changes to roll")
        + api.post_check(post_process.DoesNotRun, "git commit", "git push")
        + api.auto_roller.summary(r"^Nothing to roll\.$")
        + api.post_process(post_process.DropExpectation)
    )

    too_old_start = -48 * 60 * 60

    # A CQ failure abandons the CL, CCs the on-failure list, shows the status
    # of the CQ builds, and links to the triggering scheduler job.
    yield (
        api.auto_roller.test(
            "cq_failure",
            status="FAILURE",
            tags=[
                common.StringPair(key="scheduler_job_id", value="fuchsia/trigger-123")
            ],
        )
        + api.auto_roller.properties()
        + api.auto_roller.failure()
        + api.auto_roller.builds(
            api.auto_roller.scheduled_build(builder="scheduled"),
            api.auto_roller.running_build(builder="running"),
            api.auto_roller.failure_build(builder="failure"),
            api.auto_roller.passed_build(builder="failure", start_time=too_old_start),
            api.auto_roller.infra_failure_build(builder="infra_failure"),
            api.auto_roller.passed_build(builder="passed"),
        )
        + api.auto_roller.builds(
            api.auto_roller.scheduled_build(builder="scheduled"),
            api.auto_roller.running_build(builder="running"),
            api.auto_roller.failure_build(builder="failure"),
            api.auto_roller.passed_build(builder="failure", start_time=too_old_start),
            api.auto_roller.infra_failure_build(builder="infra_failure"),
            api.auto_roller.passed_build(builder="passed"),
            name="builds.buildbucket.search",
        )
        + api.post_check(post_process.StepFailure, "builds.project/try/failure")
        + api.post_check(post_process.StepFailure, "builds.project/try/infra_failure")
        + api.post_check(post_process.StepSuccess, "builds.project/try/running")
        + api.post_check(post_process.StepSuccess, "builds.project/try/scheduled")
        + api.post_check(post_process.MustRun, "cc")
        + api.auto_roller.abandoned_because("presubmit failed")
        + api.auto_roller.summary(r"(?s)presubmit failed\..*jobs/fuchsia/trigger-123")
        + api.post_process(post_process.DropExpectation)
    )

    # If someone abandons the roll CL, the roller fails without trying to
    # abandon it again.
    yield (
        api.auto_roller.test("abandoned", status="FAILURE")
        + api.auto_roller.properties(bot_commit=True, push_timeout_secs=6000)
        + api.auto_roller.abandoned()
        + api.auto_roller.push_option(r"l=Bot-Commit\+1")
        + api.post_check(post_process.MustRun, "CL manually abandoned")
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"CL manually abandoned")
        + api.post_process(post_process.DropExpectation)
    )

    # `force_submit` submits the CL directly instead of going through CQ.
    yield (
        api.auto_roller.test("force_submit")
        + api.auto_roller.properties(force_submit=True)
        + api.auto_roller.no_push_option(r"l=Commit-Queue")
        + api.post_check(post_process.MustRun, "force-submit change")
        + api.auto_roller.does_not_check_for_completion()
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.auto_roller.test("no_tryjobs")
        + api.auto_roller.properties(no_tryjobs=True)
        + api.auto_roller.success()
        + api.auto_roller.commit_footer_contains("No-Try: true")
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )
