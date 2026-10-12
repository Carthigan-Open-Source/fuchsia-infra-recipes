# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Example recipe for auto-rolling."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common
from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.auto_roller.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    buildbucket_util as buildbucket_util_module,
    git_checkout as git_checkout_module,
)
from RECIPE_MODULES.fuchsia.auto_roller.api import (
    CQ_SERVICE_ACCOUNT_DOMAIN,
    FAILED_DRY_RUN_MESSAGES,
    PASSED_DRY_RUN_MESSAGES,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    properties as properties_module,
    raw_io as raw_io_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    git_checkout: git_checkout_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    time: time_module.TEST_API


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

    # Do some changes to the repo.
    # ...

    # Land the changes.
    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=checkout_dir,
        commit_message="hello world!",
    )
    if change:  # For code coverage.
        change.revision  # noqa: B018

    return api.auto_roller.raw_result(change)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def test(*args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        kwargs.setdefault("execution_timeout", 100)
        return (
            api.buildbucket_util.test(*args, **kwargs)
            + api.time.seed(0)
            + api.time.step(1)
        )

    def properties(
        create_unique_change_id: bool = False,
        dry_run: bool = False,
        commit_untracked: bool = False,
        no_tryjobs: bool = False,
        force_submit: bool = False,
        include_commit_footers: Sequence[str] | None = None,
        include_sub_invs: bool = False,
        include_tryjobs: Mapping[str, Sequence[str]] | None = None,
        labels_to_set: Mapping[str, int] | None = None,
        labels_to_wait_on: Sequence[str] | None = None,
        bot_commit: bool = False,
        add_gitwatcher_ignore: bool = False,
        reviewer_emails: Sequence[str] | None = None,
        permit_recommended: bool = False,
        wait_for_merge: bool = False,
        push_timeout_secs: int = 0,
        wait_for_submittable: bool = False,
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        remote = "https://fuchsia.googlesource.com/integration"
        props = {
            "remote": remote,
            "roll_options": api.auto_roller.Options(
                remote=remote,
                bot_commit=bot_commit,
                cc_emails=["noreply@example.com"],
                cc_on_failure_emails=["onfailure@example.com"],
                cl_notify_option="ALL",
                commit_untracked=commit_untracked,
                create_unique_change_id=create_unique_change_id,
                dry_run=dry_run,
                force_submit=force_submit,
                include_commit_footers=include_commit_footers,
                include_sub_invs=include_sub_invs,
                include_tryjobs=include_tryjobs,
                labels_to_set=labels_to_set,
                labels_to_wait_on=labels_to_wait_on,
                no_tryjobs=no_tryjobs,
                roller_owners=["foo@example.com", "bar@example.com"],
                add_gitwatcher_ignore=add_gitwatcher_ignore,
                reviewer_emails=reviewer_emails,
                poll_interval_secs=10,
                permit_recommended=permit_recommended,
                wait_for_merge=wait_for_merge,
                push_options=["opt1"],
                push_timeout_secs=push_timeout_secs,
                wait_for_submittable=wait_for_submittable,
            ),
        }
        props.update(kwargs)
        return api.properties(**props)

    yield (
        test("keep_cl_for_manual_review")
        + properties(
            dry_run=True,
            reviewer_emails=["reviewer@example.com"],
        )
    )

    yield (
        test("successful_roll", execution_timeout=60 * 60)
        + properties(add_gitwatcher_ignore=True)
        + api.step_data(
            "git push",
            stdout=api.raw_io.output_text(
                "remote: Update redirected to refs/for/refs/heads/new-main"
                "%l=Bot-Commit+1,l=Commit-Queue+2."
            ),
        )
        + api.auto_roller.success()
    )

    yield (
        test("retry_push")
        + properties()
        + api.step_data("git push", retcode=1)
        # If a push step fails because the change was already pushed, it should
        # be considered a success.
        + api.step_data(
            "git push (2)",
            stderr=api.raw_io.output_text("push failed (no new changes)"),
            retcode=1,
        )
        + api.auto_roller.success()
    )

    yield (
        test("untracked_files__with_led")
        + properties(
            commit_untracked=True,
            **{"$recipe_engine/led": {"led_run_id": "led/user_example.com/abc123"}},
        )
        + api.auto_roller.success()
    )

    yield (
        test("noop")
        + properties()
        + api.step_data(
            "check for no-op commit: unstaged / ignored files",
            api.raw_io.stream_output_text(""),
        )
        + api.step_data(
            "check for no-op commit: staged files", api.raw_io.stream_output_text("")
        )
        + api.step_data("no changes to roll")
    )

    too_old_start = -48 * 60 * 60

    yield (
        test(
            "cq_failure",
            status="FAILURE",
            tags=[
                common.StringPair(key="scheduler_job_id", value="fuchsia/trigger-123")
            ],
        )
        + properties()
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
        + api.post_process(post_process.StepFailure, "builds.project/try/failure")
        + api.post_process(post_process.StepFailure, "builds.project/try/infra_failure")
        + api.post_process(post_process.StepSuccess, "builds.project/try/running")
        + api.post_process(post_process.StepSuccess, "builds.project/try/scheduled")
    )

    yield (
        test("abandoned", status="FAILURE")
        + properties(bot_commit=True, push_timeout_secs=6000)
        + api.auto_roller.abandoned()
    )

    yield (
        test("dry_run_success", execution_timeout=5 * 60)
        + properties(
            # Do not collide with other concurrent dryruns.
            create_unique_change_id=True,
            labels_to_set={"Code-Review": 8, "Bot-Commit": 12},
            dry_run=True,
        )
        + api.auto_roller.dry_run_success()
    )

    yield (
        test("dry_run_failure", status="FAILURE")
        + properties(dry_run=True)
        + api.auto_roller.dry_run_failure()
    )

    # If CQ removes the CQ+1 vote but doesn't post a comment with the dry run
    # status within the next check, it should cause an infra failure. Also,
    # ignore any messages that come before "CQ is trying the patch".
    yield (
        test("dry_run_no_comment", status="INFRA_FAILURE")
        + properties(dry_run=True)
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
    )

    # If CQ removes the CQ+1 vote but doesn't post a comment with the dry run
    # status, it should attempt another check, and succeed if the comment is
    # posted.
    yield (
        test("dry_run_slow_comment")
        + properties(dry_run=True)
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
    )

    yield (
        test("dry_run_two_checks")
        + properties(dry_run=True)
        + api.auto_roller.dry_run_incomplete(iteration=0)
        + api.auto_roller.dry_run_success(iteration=1)
    )

    yield test("force_submit") + properties(force_submit=True)

    yield (test("force_submit_dry_run") + properties(force_submit=True, dry_run=True))

    yield (test("no_tryjobs") + properties(no_tryjobs=True) + api.auto_roller.success())

    def previous_dry_run_attempt_data(success: bool) -> recipe_test_api.TestData:
        message = (
            PASSED_DRY_RUN_MESSAGES[-1] if success else FAILED_DRY_RUN_MESSAGES[-1]
        )
        return api.step_data(
            "check for identical roll",
            api.json.output(
                [
                    {
                        "_number": 456,
                        "current_revision_number": 1,
                        "status": "ABANDONED",
                        "labels": None,
                        "messages": [
                            {
                                "message": message,
                                "real_author": {
                                    "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                                },
                            },
                            {
                                "message": "Abandoned",
                                "tag": "autogenerated:gerrit:abandon",
                            },
                        ],
                    }
                ]
            ),
        )

    # If a previous identical CL passed a CQ dry run, exit immediately without
    # retrying CQ.
    yield (
        test("previous_dry_run_successful")
        + properties(dry_run=True)
        + previous_dry_run_attempt_data(success=True)
    )

    # If a previous identical CL failed a CQ dry run, exit immediately without
    # retrying CQ and turn the build red.
    yield (
        test("previous_dry_run_failed", status="FAILURE")
        + properties(dry_run=True)
        + previous_dry_run_attempt_data(success=False)
    )

    # Tryjobs should always restore and re-run presubmit even if a previous
    # identical CL already completed a dry run.
    yield (
        test("previous_dry_run_tryjob", tryjob=True)
        + properties()
        + previous_dry_run_attempt_data(success=False)
        + api.auto_roller.dry_run_success()
    )

    # Test a failure to roll due to an auto-roller timeout. Sets the
    # execution_timeout to be very close to the poll_interval so only one loop
    # is made. Here, we substitute in mock data that indicates CQ is still
    # running, but since we only try once, we will time out.
    yield (
        test("timeout", status="FAILURE", execution_timeout=18)
        + properties()
        + api.auto_roller.timeout(iteration=0)
        + api.auto_roller.timeout(iteration=1)
    )

    # Test a successful roll that passes after the final loop executes. We now
    # check status after the last sleep in case the roll passed at the last
    # second. Otherwise this test is setup as fuchsia_timeout above.
    yield (
        test("pass_last_second")
        + properties()
        + api.auto_roller.timeout(iteration=0)
        + api.auto_roller.success(iteration=1)
    )

    # If we find a previous roll with the same diff that has been abandoned, we
    # should restore it and retry CQ.
    yield (
        test("existing_roll")
        + properties()
        + api.step_data(
            "check for identical roll",
            api.json.output(
                [
                    {
                        "_number": 123,
                        "change_id": "Iabc",
                        "status": "ABANDONED",
                        "current_revision": "abc",
                        "revisions": {
                            "abc": {
                                "commit": {"message": "[roll] Previous commit message"}
                            }
                        },
                    }
                ]
            ),
        )
        + api.auto_roller.success()
    )

    # If we find a previous roll CL with the same diff that's merged, we should
    # calculate a new Change-Id to avoid a collision.
    yield (
        test("existing_roll_merged")
        + properties()
        + api.step_data(
            "check for identical roll",
            api.json.output(
                [
                    {
                        "_number": 123,
                        "change_id": "Iabc",
                        "status": "MERGED",
                        "current_revision": "abc",
                        "revisions": {
                            "abc": {
                                "commit": {"message": "[roll] Previous commit message"}
                            }
                        },
                    }
                ]
            ),
        )
        # We should also check to make the recalculated Change-Id doesn't
        # collide with another change.
        + api.post_process(post_process.MustRun, "check for identical roll (2)")
        + api.auto_roller.success()
    )

    # If we detect a previous identical roll CL that is still open, we should
    # attempt to re-CQ it.
    yield (
        test("existing_roll_not_abandoned")
        + properties()
        + api.step_data(
            "check for identical roll",
            api.json.output(
                [
                    {
                        "_number": 123,
                        "change_id": "Iabc",
                        "status": "OPEN",
                        "current_revision": "abc",
                        "revisions": {
                            "abc": {
                                "commit": {"message": "[roll] Previous commit message"}
                            }
                        },
                    }
                ]
            ),
        )
        + api.auto_roller.success()
    )

    # Non-dry run roller fails immediately because change is not submittable.
    yield (
        test("unsubmittable", status="FAILURE")
        + properties(dry_run=False)
        + api.auto_roller.dry_run_success()
    )

    # Non-dry run roller waits for submittable=True.
    yield (
        test("unsubmittable-wait", status="SUCCESS")
        + properties(
            dry_run=False,
            labels_to_set={"Commit-Queue": 0},
            wait_for_submittable=True,
        )
        + api.auto_roller.dry_run_success()
        + api.auto_roller.dry_run_success(submittable=True, iteration=1)
    )

    # Set extra labels on push, and wait for extra labels at end.
    yield (
        test("test_extra_labels")
        + properties(
            dry_run=True,
            labels_to_set={"Trigger": 1},
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.dry_run_success(labels={"Verified": {"approved": {}}})
    )

    # Recommended extra label, permit_recommended = False.
    yield (
        test("test_extra_labels_recommended", status="FAILURE")
        + properties(
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.failure(labels={"Verified": {"recommended": {}}})
    )

    # Recommended extra label, permit_recommended = True.
    yield (
        test("test_extra_labels_permit_recommended")
        + properties(
            dry_run=True,
            labels_to_wait_on=["Verified"],
            permit_recommended=True,
        )
        + api.auto_roller.dry_run_success(labels={"Verified": {"recommended": {}}})
    )

    # Disliked extra label.
    yield (
        test("test_extra_labels_disliked", status="FAILURE")
        + properties(
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.failure(labels={"Verified": {"disliked": {}}})
    )

    # Rejected extra label.
    yield (
        test("test_extra_labels_rejected", status="FAILURE")
        + properties(
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.failure(labels={"Verified": {"rejected": {}}})
    )

    # Verified label not found
    yield (
        test("test_extra_labels_not_found", status="FAILURE")
        + properties(
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.failure(labels={})
    )

    # No Commit-Queue label on target repository.
    yield (
        test("no_commit_queue")
        + properties(
            labels_to_set={"Commit-Queue": 0},
            labels_to_wait_on=["Verified"],
        )
        # Not looking for failure but without CQ failure and success look the
        # same.
        + api.auto_roller.timeout(labels={"Verified": {}}, iteration=0)
        + api.auto_roller.failure(labels={"Verified": {"approved": {}}}, iteration=1)
    )

    # Set extra commit footers to include in the dry run roll.
    yield (
        test("include_commit_footers")
        + properties(
            dry_run=True,
            include_commit_footers=[
                "Depends-On: I1234567890abcdef1234567890abcdef12345678"
            ],
        )
        + api.auto_roller.dry_run_success()
    )

    # Set extra tryjobs to include in the dry run roll.
    yield (
        test("include_tryjobs")
        + properties(
            dry_run=True,
            include_tryjobs={"luci.fuchsia.try": ["fuchsia-coverage"]},
        )
        + api.auto_roller.dry_run_success()
    )

    # Set include_sub_invs to True to include sub-invocations.
    yield (
        test("include_sub_invs")
        + properties(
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
    )

    # Set wait_for_merge to wait for CL with "MERGED" status, ignoring other Gerrit labels.
    yield (
        test("wait_for_merge")
        + properties(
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
    )

    yield (
        test("extra_labels__wait_for_merge")
        + properties(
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
    )

    # The roller should exit early if one of the extra labels is marked as
    # rejected, even if `wait_for_merge` is set, because presumably the
    # presubmit failure will prevent the CL from merging.
    yield (
        test("extra_labels__wait_for_merge__failure", status="FAILURE")
        + properties(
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
        + api.auto_roller.failure()
    )

    yield (
        test("force_submit_with_include_tryjobs")
        + properties(
            force_submit=True,
            include_tryjobs={"luci.fuchsia.try": ["fuchsia-coverage"]},
        )
        + api.expect_exception("AssertionError")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("include_tryjobs_cq_disabled")
        + properties(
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
    )

    yield (
        test("include_tryjobs_cq_disabled_failure", status="FAILURE")
        + properties(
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
    )
