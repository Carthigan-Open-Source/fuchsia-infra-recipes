# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Tests for dry-run rolls."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.auto_roller.tests.dry_run import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    git_checkout as git_checkout_module,
)
from RECIPE_MODULES.fuchsia.auto_roller.api import CQ_SERVICE_ACCOUNT_DOMAIN


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    git_checkout: git_checkout_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API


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
    # A dry run sets CQ+1 and abandons the CL once it passes. A unique Change-Id
    # means there's no need to look for an identical previous roll.
    yield (
        api.auto_roller.test("dry_run_success", execution_timeout=5 * 60)
        + api.auto_roller.properties(
            # Do not collide with other concurrent dryruns.
            create_unique_change_id=True,
            labels_to_set={"Code-Review": 8, "Bot-Commit": 12},
            dry_run=True,
        )
        + api.auto_roller.dry_run_success()
        + api.auto_roller.push_option(r"l=Commit-Queue\+1")
        + api.post_check(post_process.DoesNotRun, "check for identical roll")
        + api.auto_roller.abandoned_because("dry run passed")
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.auto_roller.test("dry_run_failure", status="FAILURE")
        + api.auto_roller.properties(dry_run=True)
        + api.auto_roller.dry_run_failure()
        + api.post_check(post_process.MustRun, "cc")
        + api.auto_roller.abandoned_because("dry run failed")
        + api.auto_roller.summary(r"presubmit failed")
        + api.post_process(post_process.DropExpectation)
    )

    # If CQ removes the CQ+1 vote but doesn't post a comment with the dry run
    # status within the next check, it should cause an infra failure. Also,
    # ignore any messages that come before "CQ is trying the patch".
    yield (
        api.auto_roller.test("dry_run_no_comment", status="INFRA_FAILURE")
        + api.auto_roller.properties(dry_run=True)
        + api.auto_roller.check_done_step_data(
            output={
                "_number": 456,
                "current_revision": "abc",
                "status": "NEW",
                "labels": {"Commit-Queue": {}},
                "messages": [
                    {
                        "message": "CQ is trying the patch",
                        "real_author": {
                            "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                        },
                    },
                ],
            },
        )
        + api.auto_roller.check_done_step_data(
            iteration=1,
            output={
                "_number": 456,
                "current_revision": "abc",
                "status": "NEW",
                "labels": {"Commit-Queue": {}},
                "messages": [
                    {
                        "message": "This CL has passed the run",
                        "real_author": {
                            "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                        },
                    },
                    {
                        "message": "CQ is trying the patch",
                        "real_author": {
                            "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                        },
                    },
                ],
            },
        )
        + api.post_check(post_process.StepException, "check for completion")
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"didn't post a message with the dry run result")
        + api.post_process(post_process.DropExpectation)
    )

    # If CQ removes the CQ+1 vote but doesn't post a comment with the dry run
    # status, it should attempt another check, and succeed if the comment is
    # posted.
    yield (
        api.auto_roller.test("dry_run_slow_comment")
        + api.auto_roller.properties(dry_run=True)
        + api.auto_roller.check_done_step_data(
            output={
                "_number": 456,
                "current_revision": "abc",
                "status": "NEW",
                "labels": {"Commit-Queue": {}},
                "messages": [
                    {
                        "message": "CQ is trying the patch",
                        "real_author": {
                            "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                        },
                    },
                ],
            },
        )
        + api.auto_roller.dry_run_success(iteration=1)
        + api.post_check(post_process.MustRun, "check for completion.check if done (1)")
        + api.auto_roller.abandoned_because("dry run passed")
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # If the dry run is still running, keep polling until it finishes.
    yield (
        api.auto_roller.test("dry_run_two_checks")
        + api.auto_roller.properties(dry_run=True)
        + api.auto_roller.dry_run_incomplete(iteration=0)
        + api.auto_roller.dry_run_success(iteration=1)
        + api.post_check(post_process.MustRun, "check for completion.check if done (1)")
        + api.auto_roller.abandoned_because("dry run passed")
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # A dry run with reviewers keeps the CL open for manual review instead of
    # waiting for CQ and abandoning it.
    yield (
        api.auto_roller.test("keep_cl_for_manual_review")
        + api.auto_roller.properties(
            dry_run=True,
            reviewer_emails=["reviewer@example.com"],
        )
        + api.auto_roller.push_option(r"r=reviewer@example\.com")
        + api.auto_roller.does_not_check_for_completion()
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # In dry-run mode, `force_submit` abandons the CL instead of submitting it.
    yield (
        api.auto_roller.test("force_submit_dry_run")
        + api.auto_roller.properties(force_submit=True, dry_run=True)
        + api.post_check(post_process.DoesNotRun, "force-submit change")
        + api.auto_roller.abandoned_because("would force-submit")
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )
