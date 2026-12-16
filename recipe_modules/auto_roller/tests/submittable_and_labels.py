# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Tests for submittability and extra Gerrit labels."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.auto_roller.tests.submittable_and_labels import (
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
    # Non-dry run roller fails immediately because change is not submittable.
    yield (
        api.auto_roller.test("unsubmittable", status="FAILURE")
        + api.auto_roller.properties(dry_run=False)
        + api.auto_roller.dry_run_success()
        + api.post_check(
            post_process.DoesNotRun, "check for completion.check if done (1)"
        )
        + api.auto_roller.abandoned_because("presubmit failed")
        + api.auto_roller.summary(r"presubmit failed")
        + api.post_process(post_process.DropExpectation)
    )

    # Non-dry run roller waits for submittable=True.
    yield (
        api.auto_roller.test("unsubmittable-wait")
        + api.auto_roller.properties(
            dry_run=False,
            labels_to_set={"Commit-Queue": 0},
            wait_for_submittable=True,
        )
        + api.auto_roller.dry_run_success()
        + api.auto_roller.dry_run_success(submittable=True, iteration=1)
        + api.post_check(post_process.MustRun, "check for completion.check if done (1)")
        + api.post_check(post_process.MustRun, "force-submit change")
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # Set extra labels on push, and wait for extra labels at end.
    yield (
        api.auto_roller.test("test_extra_labels")
        + api.auto_roller.properties(
            dry_run=True,
            labels_to_set={"Trigger": 1},
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.dry_run_success(labels={"Verified": {"approved": {}}})
        + api.auto_roller.checked_label("Verified", "succeeded", vote="approved")
        + api.auto_roller.push_option(r"l=Trigger\+1")
        + api.post_check(post_process.MustRun, "sleep 300")
        + api.auto_roller.abandoned_because("dry run passed")
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # Recommended extra label, permit_recommended = False.
    yield (
        api.auto_roller.test("test_extra_labels_recommended", status="FAILURE")
        + api.auto_roller.properties(
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.failure(labels={"Verified": {"recommended": {}}})
        + api.auto_roller.checked_label("Verified", "failed", vote="recommended")
        + api.auto_roller.abandoned_because("presubmit failed")
        + api.auto_roller.summary(r"presubmit failed")
        + api.post_process(post_process.DropExpectation)
    )

    # Recommended extra label, permit_recommended = True.
    yield (
        api.auto_roller.test("test_extra_labels_permit_recommended")
        + api.auto_roller.properties(
            dry_run=True,
            labels_to_wait_on=["Verified"],
            permit_recommended=True,
        )
        + api.auto_roller.dry_run_success(labels={"Verified": {"recommended": {}}})
        + api.auto_roller.checked_label("Verified", "succeeded", vote="recommended")
        + api.auto_roller.abandoned_because("dry run passed")
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # Disliked extra label.
    yield (
        api.auto_roller.test("test_extra_labels_disliked", status="FAILURE")
        + api.auto_roller.properties(
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.failure(labels={"Verified": {"disliked": {}}})
        + api.auto_roller.checked_label("Verified", "failed", vote="disliked")
        + api.auto_roller.abandoned_because("presubmit failed")
        + api.auto_roller.summary(r"presubmit failed")
        + api.post_process(post_process.DropExpectation)
    )

    # Rejected extra label.
    yield (
        api.auto_roller.test("test_extra_labels_rejected", status="FAILURE")
        + api.auto_roller.properties(
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.failure(labels={"Verified": {"rejected": {}}})
        + api.auto_roller.checked_label("Verified", "failed", vote="rejected")
        + api.auto_roller.abandoned_because("presubmit failed")
        + api.auto_roller.summary(r"presubmit failed")
        + api.post_process(post_process.DropExpectation)
    )

    # Verified label not found
    yield (
        api.auto_roller.test("test_extra_labels_not_found", status="FAILURE")
        + api.auto_roller.properties(
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.failure(labels={})
        + api.auto_roller.checked_label("Verified", "no such label")
        + api.auto_roller.abandoned_because("presubmit failed")
        + api.auto_roller.summary(r"presubmit failed")
        + api.post_process(post_process.DropExpectation)
    )

    # No Commit-Queue label on target repository. The roller waits for the
    # extra labels and then submits the CL itself.
    yield (
        api.auto_roller.test("no_commit_queue")
        + api.auto_roller.properties(
            labels_to_set={"Commit-Queue": 0},
            labels_to_wait_on=["Verified"],
        )
        # Not looking for failure but without CQ failure and success look the
        # same.
        + api.auto_roller.timeout(labels={"Verified": {}}, iteration=0)
        + api.auto_roller.failure(labels={"Verified": {"approved": {}}}, iteration=1)
        + api.auto_roller.checked_label("Verified", "incomplete", iteration=0)
        + api.auto_roller.checked_label(
            "Verified", "succeeded", vote="approved", iteration=1
        )
        + api.auto_roller.no_push_option(r"l=Commit-Queue")
        + api.post_check(post_process.MustRun, "force-submit change")
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )
