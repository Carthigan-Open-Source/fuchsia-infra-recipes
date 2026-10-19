# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Tests for reusing results and CLs from previous identical rolls."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.auto_roller.tests.previous_run_cache import (
    InputProperties,
)

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    git_checkout as git_checkout_module,
)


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
    # If a previous identical CL passed a CQ dry run, exit immediately without
    # retrying CQ.
    yield (
        api.auto_roller.test("previous_dry_run_successful")
        + api.auto_roller.properties(dry_run=True)
        + api.auto_roller.previous_dry_run_attempt_data(success=True)
        + api.post_check(post_process.MustRun, "no new changes to dry-run")
        + api.post_check(post_process.MustRun, "dry run passed")
        + api.post_check(post_process.DoesNotRun, "git push")
        + api.auto_roller.does_not_check_for_completion()
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # If a previous identical CL failed a CQ dry run, exit immediately without
    # retrying CQ and turn the build red.
    yield (
        api.auto_roller.test("previous_dry_run_failed", status="FAILURE")
        + api.auto_roller.properties(dry_run=True)
        + api.auto_roller.previous_dry_run_attempt_data(success=False)
        + api.post_check(post_process.MustRun, "no new changes to dry-run")
        + api.post_check(post_process.MustRun, "dry run failed")
        + api.post_check(post_process.DoesNotRun, "git push")
        + api.auto_roller.does_not_check_for_completion()
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"presubmit failed")
        + api.post_process(post_process.DropExpectation)
    )

    # Tryjobs should always restore and re-run presubmit even if a previous
    # identical CL already completed a dry run.
    yield (
        api.auto_roller.test("previous_dry_run_tryjob", tryjob=True)
        + api.auto_roller.properties()
        + api.auto_roller.previous_dry_run_attempt_data(success=False)
        + api.auto_roller.dry_run_success()
        + api.post_check(post_process.MustRun, "restore CL from previous roll attempt")
        + api.post_check(post_process.DoesNotRun, "no new changes to dry-run")
        + api.auto_roller.push_option(r"l=Commit-Queue\+1")
        + api.auto_roller.checks_for_completion()
        + api.auto_roller.abandoned_because("dry run passed")
        + api.post_process(post_process.DropExpectation)
    )

    # If we find a previous roll with the same diff that has been abandoned, we
    # should restore it and retry CQ.
    yield (
        api.auto_roller.test("existing_roll")
        + api.auto_roller.properties()
        + api.auto_roller.identical_roll_data("ABANDONED")
        + api.auto_roller.success()
        + api.post_check(post_process.MustRun, "restore CL from previous roll attempt")
        + api.post_check(post_process.MustRun, "git push")
        + api.auto_roller.summary(
            r"^Roll succeeded\..*" + api.auto_roller.DEFAULT_CHANGE_ID
        )
        + api.post_process(post_process.DropExpectation)
    )

    # If we find a previous roll CL with the same diff that's merged, we should
    # calculate a new Change-Id to avoid a collision.
    yield (
        api.auto_roller.test("existing_roll_merged")
        + api.auto_roller.properties()
        + api.auto_roller.identical_roll_data("MERGED")
        + api.auto_roller.success()
        + api.auto_roller.change_id_is_not(
            "calculate Change-Id (2)", api.auto_roller.DEFAULT_CHANGE_ID
        )
        # We should also check to make the recalculated Change-Id doesn't
        # collide with another change.
        + api.post_check(post_process.MustRun, "check for identical roll (2)")
        + api.post_check(
            post_process.DoesNotRun, "restore CL from previous roll attempt"
        )
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # If we detect a previous identical roll CL that is still open, we should
    # attempt to re-CQ it.
    yield (
        api.auto_roller.test("existing_roll_not_abandoned")
        + api.auto_roller.properties()
        + api.auto_roller.identical_roll_data("OPEN")
        + api.auto_roller.success()
        + api.post_check(post_process.MustRun, "reusing CL from previous roll attempt")
        + api.post_check(
            post_process.DoesNotRun, "restore CL from previous roll attempt"
        )
        + api.post_check(post_process.MustRun, "git push")
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )
