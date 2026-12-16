# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Tests for extra tryjobs, commit footers, and waiting for merge."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    builds_service as builds_service_pb,
)
from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.auto_roller.tests.tryjobs_and_merges import (
    InputProperties,
)

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    git_checkout as git_checkout_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    git_checkout: git_checkout_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket: buildbucket_module.TEST_API
    json: json_module.TEST_API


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
    # Set extra commit footers to include in the dry run roll.
    yield (
        api.auto_roller.test("include_commit_footers")
        + api.auto_roller.properties(
            dry_run=True,
            include_commit_footers=[
                "Depends-On: I1234567890abcdef1234567890abcdef12345678"
            ],
        )
        + api.auto_roller.dry_run_success()
        + api.auto_roller.commit_footer_contains(
            "Depends-On: I1234567890abcdef1234567890abcdef12345678"
        )
        + api.auto_roller.abandoned_because("dry run passed")
        + api.post_process(post_process.DropExpectation)
    )

    # Set extra tryjobs to include in the dry run roll. With CQ enabled, CQ
    # runs them, so the roller doesn't trigger them itself.
    yield (
        api.auto_roller.test("include_tryjobs")
        + api.auto_roller.properties(
            dry_run=True,
            include_tryjobs={"luci.fuchsia.try": ["fuchsia-coverage"]},
        )
        + api.auto_roller.dry_run_success()
        + api.auto_roller.commit_footer_contains(
            "Cq-Include-Trybots: luci.fuchsia.try:fuchsia-coverage"
        )
        + api.post_check(post_process.DoesNotRun, "trigger tryjobs")
        + api.auto_roller.abandoned_because("dry run passed")
        + api.post_process(post_process.DropExpectation)
    )

    # Set include_sub_invs to True to include sub-invocations.
    yield (
        api.auto_roller.test("include_sub_invs")
        + api.auto_roller.properties(
            dry_run=True,
            include_sub_invs=True,
        )
        + api.auto_roller.dry_run_success()
        + api.auto_roller.builds(
            api.auto_roller.passed_build(
                builder="passed",
            ),
            name="check for completion.check if done (0).buildbucket.search",
        )
        + api.post_check(
            post_process.MustRun,
            "check for completion.check if done (0)."
            "resultdb.update_included_invocations",
        )
        + api.auto_roller.abandoned_because("dry run passed")
        + api.post_process(post_process.DropExpectation)
    )

    # Set wait_for_merge to wait for CL with "MERGED" status, ignoring other
    # Gerrit labels.
    yield (
        api.auto_roller.test("wait_for_merge")
        + api.auto_roller.properties(
            labels_to_set={"Commit-Queue": 0},
            wait_for_merge=True,
        )
        + api.auto_roller.check_done_step_data(
            output={
                "_number": 456,
                "current_revision": "abc",
                "status": "NEW",
            },
        )
        + api.auto_roller.check_done_step_data(
            iteration=1,
            output={
                "_number": 456,
                "current_revision": "abc",
                "status": "MERGED",
            },
        )
        + api.auto_roller.success(iteration=1)
        + api.auto_roller.no_push_option(r"l=Commit-Queue")
        + api.post_check(post_process.MustRun, "check for completion.check if done (1)")
        + api.post_check(post_process.DoesNotRun, "force-submit change")
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # With extra labels, `wait_for_merge` still waits for the CL to merge.
    yield (
        api.auto_roller.test("extra_labels__wait_for_merge")
        + api.auto_roller.properties(
            labels_to_wait_on=["Verified"],
            wait_for_merge=True,
        )
        + api.auto_roller.check_done_step_data(
            output={
                "_number": 456,
                "current_revision": "abc",
                "labels": {"Verified": {"approved": {}}},
                "status": "NEW",
            },
        )
        + api.auto_roller.check_done_step_data(
            iteration=1,
            output={
                "_number": 456,
                "current_revision": "abc",
                "labels": {"Verified": {"approved": {}}},
                "status": "MERGED",
            },
        )
        + api.auto_roller.success(iteration=1)
        + api.auto_roller.checked_label("Verified", "succeeded", vote="approved")
        + api.post_check(post_process.MustRun, "check for completion.check if done (1)")
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # The roller should exit early if one of the extra labels is marked as
    # rejected, even if `wait_for_merge` is set, because presumably the
    # presubmit failure will prevent the CL from merging.
    yield (
        api.auto_roller.test("extra_labels__wait_for_merge__failure", status="FAILURE")
        + api.auto_roller.properties(
            labels_to_wait_on=["Verified"],
            wait_for_merge=True,
        )
        + api.auto_roller.check_done_step_data(
            output={
                "_number": 456,
                "current_revision": "abc",
                "labels": {
                    "Verified": {
                        "rejected": {},
                    }
                },
                "status": "NEW",
            },
        )
        + api.auto_roller.checked_label("Verified", "failed", vote="rejected")
        + api.post_check(
            post_process.DoesNotRun, "check for completion.check if done (1)"
        )
        + api.auto_roller.abandoned_because("presubmit failed")
        + api.auto_roller.summary(r"presubmit failed")
        + api.post_process(post_process.DropExpectation)
    )

    # `force_submit` and `include_tryjobs` are incompatible.
    yield (
        api.auto_roller.test("force_submit_with_include_tryjobs")
        + api.auto_roller.properties(
            force_submit=True,
            include_tryjobs={"luci.fuchsia.try": ["fuchsia-coverage"]},
        )
        + api.expect_exception("AssertionError")
        + api.post_check(post_process.DoesNotRun, "git push")
        + api.auto_roller.does_not_abandon()
        + api.post_process(post_process.DropExpectation)
    )

    # When CQ is disabled, the roller triggers and collects the extra tryjobs
    # itself instead of relying on CQ. Verify that triggering runs under a tight
    # deadline while collecting stays outside it with the full execution timeout.
    def check_tryjob_deadlines(check, steps):
        trigger_step = steps["trigger tryjobs.schedule"]
        if check("deadline" in trigger_step.luci_context):
            check(trigger_step.luci_context["deadline"]["soft_deadline"] <= 16 * 60)
        collect_step = steps["collect tryjobs.collect.wait"]
        check("deadline" not in collect_step.luci_context)
        check(collect_step.timeout > 21 * 3600)

    yield (
        api.auto_roller.test("include_tryjobs_cq_disabled", execution_timeout=22 * 3600)
        + api.auto_roller.properties(
            dry_run=True,
            include_tryjobs={"luci.fuchsia.try": ["fuchsia-coverage"]},
            labels_to_set={"Commit-Queue": 0},
        )
        + api.step_data(
            "get change details",
            api.json.output(
                {
                    "_number": 123456,
                    "current_revision": "abc123",
                    "current_revision_number": 3,
                    "status": "NEW",
                }
            ),
        )
        + api.auto_roller.trigger_tryjobs(
            [
                api.buildbucket.try_build_message(
                    project="fuchsia",
                    bucket="try",
                    builder="fuchsia-coverage",
                )
            ]
        )
        + api.auto_roller.collect_tryjobs(
            [
                api.buildbucket.try_build_message(
                    project="fuchsia",
                    bucket="try",
                    builder="fuchsia-coverage",
                    status="SUCCESS",
                )
            ]
        )
        + api.post_check(post_process.MustRun, "trigger tryjobs", "collect tryjobs")
        + api.post_check(check_tryjob_deadlines)
        + api.auto_roller.does_not_check_for_completion()
        + api.auto_roller.abandoned_because("dry run passed")
        + api.auto_roller.summary(r"^Dry run succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.auto_roller.test("include_tryjobs_cq_disabled_failure", status="FAILURE")
        + api.auto_roller.properties(
            dry_run=True,
            include_tryjobs={"luci.fuchsia.try": ["fuchsia-coverage"]},
            labels_to_set={"Commit-Queue": 0},
        )
        + api.step_data(
            "get change details",
            api.json.output(
                {
                    "_number": 123456,
                    "current_revision": "abc123",
                    "current_revision_number": 3,
                    "status": "NEW",
                }
            ),
        )
        + api.auto_roller.trigger_tryjobs(
            [
                api.buildbucket.try_build_message(
                    project="fuchsia",
                    bucket="try",
                    builder="fuchsia-coverage",
                )
            ]
        )
        + api.auto_roller.collect_tryjobs(
            [
                api.buildbucket.try_build_message(
                    project="fuchsia",
                    bucket="try",
                    builder="fuchsia-coverage",
                    status="FAILURE",
                )
            ]
        )
        + api.post_check(post_process.StepFailure, "collect tryjobs")
        + api.auto_roller.abandoned_because("dry run failed")
        + api.auto_roller.summary(r"presubmit failed")
        + api.post_process(post_process.DropExpectation)
    )

    # `force_submit` and `nonblocking_tryjobs` are incompatible.
    yield (
        api.auto_roller.test("force_submit_with_nonblocking_tryjobs")
        + api.auto_roller.properties(
            force_submit=True,
            nonblocking_tryjobs={"luci.fuchsia.try": ["perfcompare"]},
        )
        + api.expect_exception("AssertionError")
        + api.post_check(post_process.DoesNotRun, "git push")
        + api.auto_roller.does_not_abandon()
        + api.post_process(post_process.DropExpectation)
    )

    # Trigger non-blocking tryjobs fire-and-forget on a new production roll
    # without adding Cq-Include-Trybots or waiting for completion.
    yield (
        api.auto_roller.test("nonblocking_tryjobs")
        + api.auto_roller.properties(
            nonblocking_tryjobs={"luci.fuchsia.try": ["perfcompare"]},
        )
        + api.step_data(
            "get change details",
            api.json.output(
                {
                    "_number": 123456,
                    "current_revision": "abc123",
                    "current_revision_number": 1,
                    "status": "NEW",
                }
            ),
        )
        + api.auto_roller.trigger_tryjobs(
            [
                api.buildbucket.try_build_message(
                    project="fuchsia",
                    bucket="try",
                    builder="perfcompare",
                )
            ],
            step_name="trigger nonblocking tryjobs",
        )
        + api.auto_roller.success()
        + api.post_check(
            post_process.StepCommandDoesNotContain,
            "git commit",
            ["Cq-Include-Trybots"],
        )
        + api.post_check(post_process.MustRun, "trigger nonblocking tryjobs")
        + api.post_check(
            post_process.LogContains,
            "trigger nonblocking tryjobs.schedule",
            "request",
            [
                '"builder": "perfcompare"',
                '"bucket": "try"',
                '"project": "fuchsia"',
                '"canOutliveParent": "YES"',
                '"change": "123456"',
                '"patchset": "1"',
                '"isExportRootOverride": true',
            ],
        )
        + api.post_check(post_process.DoesNotRun, "collect tryjobs")
        + api.auto_roller.checks_for_completion()
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # Do not trigger non-blocking tryjobs in dry-run mode.
    yield (
        api.auto_roller.test("nonblocking_tryjobs_dry_run")
        + api.auto_roller.properties(
            dry_run=True,
            nonblocking_tryjobs={"luci.fuchsia.try": ["perfcompare"]},
        )
        + api.auto_roller.dry_run_success()
        + api.post_check(post_process.DoesNotRun, "trigger nonblocking tryjobs")
        + api.auto_roller.abandoned_because("dry run passed")
        + api.post_process(post_process.DropExpectation)
    )

    # Do not trigger non-blocking tryjobs when no_tryjobs is set.
    yield (
        api.auto_roller.test("nonblocking_tryjobs_no_tryjobs")
        + api.auto_roller.properties(
            no_tryjobs=True,
            nonblocking_tryjobs={"luci.fuchsia.try": ["perfcompare"]},
        )
        + api.auto_roller.success()
        + api.post_check(post_process.DoesNotRun, "trigger nonblocking tryjobs")
        + api.auto_roller.checks_for_completion()
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # Do not re-trigger non-blocking tryjobs when reusing an identical CL.
    yield (
        api.auto_roller.test("nonblocking_tryjobs_reused_cl")
        + api.auto_roller.properties(
            nonblocking_tryjobs={"luci.fuchsia.try": ["perfcompare"]},
        )
        + api.step_data(
            "check for identical roll",
            api.json.output(
                [
                    {
                        "_number": 456,
                        "current_revision_number": 1,
                        "status": "ABANDONED",
                    }
                ]
            ),
        )
        + api.auto_roller.success()
        + api.post_check(post_process.MustRun, "restore CL from previous roll attempt")
        + api.post_check(post_process.DoesNotRun, "trigger nonblocking tryjobs")
        + api.auto_roller.checks_for_completion()
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # Failure to trigger non-blocking tryjobs warns but does not block the roll.
    yield (
        api.auto_roller.test("nonblocking_tryjobs_schedule_failure")
        + api.auto_roller.properties(
            nonblocking_tryjobs={"luci.fuchsia.try": ["perfcompare"]},
        )
        + api.step_data(
            "get change details",
            api.json.output(
                {
                    "_number": 123456,
                    "current_revision": "abc123",
                    "current_revision_number": 1,
                    "status": "NEW",
                }
            ),
        )
        + api.buildbucket.simulated_schedule_output(
            batch_response=builds_service_pb.BatchResponse(
                responses=[{"error": {"code": 7, "message": "permission denied"}}]
            ),
            step_name="trigger nonblocking tryjobs.schedule",
        )
        + api.auto_roller.success()
        + api.post_check(
            post_process.StepWarning, "failed to trigger nonblocking tryjobs"
        )
        + api.auto_roller.checks_for_completion()
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )

    # Combining nonblocking_tryjobs with CQ-disabled include_tryjobs only
    # fetches change details once and triggers both sets of tryjobs.
    yield (
        api.auto_roller.test("nonblocking_tryjobs_with_include_tryjobs_cq_disabled")
        + api.auto_roller.properties(
            nonblocking_tryjobs={"luci.fuchsia.try": ["perfcompare"]},
            include_tryjobs={"luci.fuchsia.try": ["fuchsia-coverage"]},
            labels_to_set={"Commit-Queue": 0},
        )
        + api.step_data(
            "get change details",
            api.json.output(
                {
                    "_number": 123456,
                    "current_revision": "abc123",
                    "current_revision_number": 1,
                    "status": "NEW",
                }
            ),
        )
        + api.auto_roller.trigger_tryjobs(
            [
                api.buildbucket.try_build_message(
                    project="fuchsia",
                    bucket="try",
                    builder="perfcompare",
                )
            ],
            step_name="trigger nonblocking tryjobs",
        )
        + api.auto_roller.trigger_tryjobs(
            [
                api.buildbucket.try_build_message(
                    project="fuchsia",
                    bucket="try",
                    builder="fuchsia-coverage",
                )
            ],
        )
        + api.auto_roller.collect_tryjobs(
            [
                api.buildbucket.try_build_message(
                    project="fuchsia",
                    bucket="try",
                    builder="fuchsia-coverage",
                    status="SUCCESS",
                )
            ]
        )
        + api.post_check(
            post_process.MustRun,
            "get change details",
            "trigger nonblocking tryjobs",
            "trigger tryjobs",
            "collect tryjobs",
        )
        + api.post_check(post_process.DoesNotRun, "get change details (2)")
        + api.auto_roller.does_not_abandon()
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )
