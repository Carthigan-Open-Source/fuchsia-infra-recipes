# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Example recipe for auto-rolling."""

from recipe_engine.post_process import MustRun

from RECIPE_MODULES.fuchsia.auto_roller.api import (
    CQ_SERVICE_ACCOUNT_DOMAIN,
    FAILED_DRY_RUN_MESSAGES,
    PASSED_DRY_RUN_MESSAGES,
    KeepCLOptions,
)

from PB.go.chromium.org.luci.buildbucket.proto import common
from PB.recipe_modules.fuchsia.auto_roller.tests.full import InputProperties

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/buildbucket_util",
    "fuchsia/git_checkout",
    "recipe_engine/json",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    checkout_dir, _ = api.git_checkout(props.remote)

    # Do some changes to the repo.
    # ...

    # Generate a commit message (for CIPD package rolls only).
    api.auto_roller.generate_package_roll_message(
        ["foo", "bar"],
        "version:2",
        old_version="version:1",
        dry_run=props.roll_options.dry_run,
    )

    # Land the changes.
    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=checkout_dir,
        commit_message="hello world!",
    )
    if change:  # For code coverage.
        change.revision  # pylint: disable=pointless-statement

    return api.auto_roller.raw_result(change)


def GenTests(api):
    def properties(
        create_unique_change_id=False,
        dry_run=False,
        commit_untracked=False,
        no_tryjobs=False,
        force_submit=False,
        include_tryjobs=None,
        labels_to_set=None,
        labels_to_wait_on=None,
        bot_commit=False,
        add_gitwatcher_ignore=False,
        keep_cl=KeepCLOptions.NEVER,
        reviewer_emails=None,
        **kwargs,
    ):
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
                include_tryjobs=include_tryjobs,
                labels_to_set=labels_to_set,
                labels_to_wait_on=labels_to_wait_on,
                no_tryjobs=no_tryjobs,
                roller_owners=["foo@example.com", "bar@example.com"],
                add_gitwatcher_ignore=add_gitwatcher_ignore,
                keep_cl=keep_cl,
                reviewer_emails=reviewer_emails,
            ),
            "poll_interval_secs": 0.001,
            "poll_timeout_secs": 0.1,
        }
        props.update(kwargs)
        return api.properties(**props)

    # Set keep_cl to always.
    yield (
        api.buildbucket_util.test("keep_cl_always", status="failure")
        + properties(
            dry_run=True,
            keep_cl=KeepCLOptions.ALWAYS,
        )
        + api.auto_roller.dry_run_failure()
    )

    yield (
        api.buildbucket_util.test("keep_cl_for_manual_review", status="failure")
        + properties(
            dry_run=True,
            reviewer_emails=["reviewer@example.com"],
        )
        + api.auto_roller.dry_run_failure()
    )

    yield (
        api.buildbucket_util.test("successful_roll", execution_timeout=60 * 60)
        + properties(poll_timeout_secs=None, add_gitwatcher_ignore=True)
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
        api.buildbucket_util.test("retry_push")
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
        api.buildbucket_util.test("untracked_files__with_led")
        + properties(
            commit_untracked=True,
            **{"$recipe_engine/led": {"led_run_id": "led/user_example.com/abc123"}},
        )
        + api.auto_roller.success()
    )

    yield (
        api.buildbucket_util.test("noop")
        + properties()
        + api.step_data("check for no-op commit", api.raw_io.stream_output_text(""))
    )

    yield (
        api.buildbucket_util.test(
            "cq_failure",
            status="failure",
            tags=[
                common.StringPair(key="scheduler_job_id", value="fuchsia/trigger-123")
            ],
        )
        + properties()
        + api.auto_roller.failure()
    )

    yield (
        api.buildbucket_util.test("abandoned", status="failure")
        + properties(bot_commit=True)
        + api.auto_roller.abandoned()
    )

    yield (
        api.buildbucket_util.test("dry_run_success", execution_timeout=5 * 60)
        + properties(
            # Do not collide with other concurrent dryruns.
            create_unique_change_id=True,
            dry_run=True,
            poll_timeout_secs=None,
        )
        + api.auto_roller.dry_run_success()
    )

    yield (
        api.buildbucket_util.test("dry_run_failure", status="failure")
        + properties(dry_run=True)
        + api.auto_roller.dry_run_failure()
    )

    # If CQ removes the CQ+1 vote but doesn't post a comment with the dry run
    # status within the next check, it should cause an infra failure.
    yield (
        api.buildbucket_util.test("dry_run_no_comment", status="infra_failure")
        + properties(dry_run=True)
        + api.step_data(
            "check for completion.check if done (0)",
            api.json.output(
                {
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
                }
            ),
        )
        + api.step_data(
            "check for completion.check if done (1)",
            api.json.output(
                {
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
                }
            ),
        )
    )

    # If CQ removes the CQ+1 vote but doesn't post a comment with the dry run
    # status, it should attempt another check, and succeed if the comment is
    # posted.
    yield (
        api.buildbucket_util.test("dry_run_slow_comment")
        + properties(dry_run=True)
        + api.step_data(
            "check for completion.check if done (0)",
            api.json.output(
                {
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
                }
            ),
        )
        + api.auto_roller.dry_run_success(iteration=1)
    )

    yield (
        api.buildbucket_util.test("dry_run_two_checks")
        + properties(dry_run=True)
        + api.auto_roller.dry_run_incomplete(iteration=0)
        + api.auto_roller.dry_run_success(iteration=1)
    )

    yield api.buildbucket_util.test("force_submit") + properties(force_submit=True)

    yield (
        api.buildbucket_util.test("force_submit_dry_run")
        + properties(force_submit=True, dry_run=True)
    )

    yield (
        api.buildbucket_util.test("no_tryjobs")
        + properties(no_tryjobs=True)
        + api.auto_roller.success()
    )

    def previous_dry_run_attempt_data(success):
        message = (
            PASSED_DRY_RUN_MESSAGES[-1] if success else FAILED_DRY_RUN_MESSAGES[-1]
        )
        return api.step_data(
            "check for identical roll",
            api.json.output(
                [
                    {
                        "_number": 456,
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
        api.buildbucket_util.test("previous_dry_run_successful")
        + properties(dry_run=True)
        + previous_dry_run_attempt_data(success=True)
    )

    # If a previous identical CL failed a CQ dry run, exit immediately without
    # retrying CQ and turn the build red.
    yield (
        api.buildbucket_util.test("previous_dry_run_failed", status="failure")
        + properties(dry_run=True)
        + previous_dry_run_attempt_data(success=False)
    )

    # Test a failure to roll due to an auto-roller timeout. Sets the
    # poll_timeout to be very close to the poll_interval so only one loop is
    # made. Here, we substitute in mock data that indicates CQ is still running,
    # but since we only try once, we will time out.
    yield (
        api.buildbucket_util.test("timeout", status="failure")
        + properties(poll_interval_secs=0.001, poll_timeout_secs=0.0015)
        + api.auto_roller.timeout(iteration=0)
        + api.auto_roller.timeout(iteration=1)
    )

    # Test a successful roll that passes after the final loop executes. We now
    # check status after the last sleep in case the roll passed at the last
    # second. Otherwise this test is setup as fuchsia_timeout above.
    yield (
        api.buildbucket_util.test("pass_last_second")
        + properties()
        + api.auto_roller.timeout(iteration=0)
        + api.auto_roller.success(iteration=1)
    )

    # Test a successful roll with integral arguments to poll_*_secs.  This tests
    # for any regression in supporting integral values for polling-related
    # properties.
    yield (
        api.buildbucket_util.test("integral_poll_secs")
        + properties(poll_interval_secs=1, poll_timeout_secs=1)
        + api.auto_roller.success()
    )

    # If we find a previous roll with the same diff that has been abandoned, we
    # should restore it and retry CQ.
    yield (
        api.buildbucket_util.test("existing_roll")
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
        api.buildbucket_util.test("existing_roll_merged")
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
        + api.post_process(MustRun, "check for identical roll (2)")
        + api.auto_roller.success()
    )

    # If we detect a previous identical roll CL that is still open, we should
    # attempt to re-CQ it.
    yield (
        api.buildbucket_util.test("existing_roll_not_abandoned")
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

    # Set extra labels on push, and wait for extra labels at end.
    yield (
        api.buildbucket_util.test("test_extra_labels")
        + properties(
            labels_to_set={"Trigger": 1},
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.success(
            labels={"Verified": {"approved": {}}, "Commit-Queue": {}}
        )
    )

    # Rejected extra label.
    yield (
        api.buildbucket_util.test("test_extra_labels_rejected", status="failure")
        + properties(
            labels_to_set={"Trigger": 1},
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.failure(
            labels={"Verified": {"rejected": {}}, "Commit-Queue": {}}
        )
    )

    # Verified label not found
    yield (
        api.buildbucket_util.test("test_extra_labels_not_found", status="failure")
        + properties(
            labels_to_set={"Trigger": 1},
            labels_to_wait_on=["Verified"],
        )
        + api.auto_roller.failure(labels={"Commit-Queue": {}})
    )

    # No Commit-Queue label on target repository.
    yield (
        api.buildbucket_util.test("no_commit_queue")
        + properties(
            labels_to_set={"Commit-Queue": 0},
            labels_to_wait_on=["Verified"],
        )
        # Not looking for failure but without CQ failure and success look the
        # same.
        + api.auto_roller.timeout(labels={"Verified": {}}, iteration=0)
        + api.auto_roller.failure(labels={"Verified": {"approved": {}}}, iteration=1)
    )

    # Set extra tryjobs to include in the dry run roll.
    yield (
        api.buildbucket_util.test("include_tryjobs")
        + properties(
            dry_run=True,
            include_tryjobs={"luci.fuchsia.try": ["fuchsia-coverage"]},
        )
        + api.auto_roller.dry_run_success()
    )
