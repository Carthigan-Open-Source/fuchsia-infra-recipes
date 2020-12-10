# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Example recipe for auto-rolling."""

from recipe_engine.config import Dict, List
from recipe_engine.post_process import MustRun
from recipe_engine.recipe_api import Property

from RECIPE_MODULES.fuchsia.auto_roller.api import (
    CQ_DRY_RUN_MESSAGE_TAG,
    FAILED_DRY_RUN_MESSAGE,
    PASSED_DRY_RUN_MESSAGE,
)

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/gerrit",
    "fuchsia/git",
    "fuchsia/gitiles",
    "fuchsia/jiri",
    "fuchsia/status_check",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
]

PROPERTIES = {
    "project": Property(kind=str, help="Gerrit project", default=None),
    "remote": Property(kind=str, help="Remote repository"),
    "commit_untracked_files": Property(
        kind=bool, default=False, help="Whether to commit untracked files"
    ),
    "dry_run": Property(
        kind=bool,
        default=False,
        help="Whether to dry-run the auto-roller (CQ+1 and abandon the change)",
    ),
    "force_submit": Property(
        kind=bool,
        default=False,
        help="Whether to force-submit the change, bypassing CQ",
    ),
    "no_tryjobs": Property(
        kind=bool, default=False, help="Whether CQ should skip running tryjobs",
    ),
    "labels_to_set": Property(
        kind=Dict(), default=None, help="Extra labels to set on push.",  # str->int
    ),
    "labels_to_wait_on": Property(
        kind=List(str), default=None, help="Extra labels to wait on before submitting.",
    ),
}


def RunSteps(
    api,
    project,
    remote,
    commit_untracked_files,
    dry_run,
    force_submit,
    no_tryjobs,
    labels_to_set,
    labels_to_wait_on,
):
    # Check out the repo.
    api.git.checkout(remote)

    gerrit_host = api.gerrit.host_from_remote_url(remote)

    # Do some changes to the repo.
    # ...

    # Land the changes.
    change = api.auto_roller.attempt_roll(
        gerrit_host,
        gerrit_project=project,
        repo_dir=api.path["start_dir"].join(project),
        commit_message="hello world!",
        commit_untracked=commit_untracked_files,
        force_submit=force_submit,
        no_tryjobs=no_tryjobs,
        dry_run=dry_run,
        labels_to_set=labels_to_set,
        labels_to_wait_on=labels_to_wait_on,
    )
    if change:  # For code coverage.
        assert change.public_url
        change.revision  # pylint: disable=pointless-statement

    # Update project manifest
    api.auto_roller.update_manifest_project(
        manifest="minimal", project_name="fuchsia", revision="revision", updated_deps={}
    )

    # Update package manifest
    api.auto_roller.update_manifest_package(
        manifest="minimal",
        package_name="package_name",
        version="git_revision:revision",
        updated_deps={},
    )
    return api.auto_roller.raw_result(change)


def GenTests(api):
    mock_manifest_data = api.jiri.read_manifest_element(
        manifest="minimal",
        element_name="fuchsia",
        element_type="project",
        test_output={"remote": "https://fuchsia.googlesource.com/fuchsia",},
    )
    mock_log_data = api.gitiles.log("log fuchsia", "A")

    noop_edit = api.step_data("jiri edit fuchsia", api.json.output({"projects": []}))

    noop_package_edit = api.step_data(
        "jiri edit package_name", api.json.output({"packages": []})
    )

    # Test a successful roll of fuchsia into integration w/ manifest update.
    yield (
        api.status_check.test("fuchsia-manifest-update")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + api.auto_roller.success()
        + mock_manifest_data
        + mock_log_data
    )

    # Test a successful roll of fuchsia into integration w/ no-op manifest
    # update.
    yield (
        api.status_check.test("fuchsia-no-manifest-update")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + api.auto_roller.success()
        + mock_manifest_data
        + noop_edit
    )

    # Test a successful roll of fuchsia into integration w/ no-op package update.
    yield (
        api.status_check.test("no-package-update")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + api.auto_roller.success()
        + mock_manifest_data
        + mock_log_data
        + noop_package_edit
    )

    # Test a successful roll of fuchsia into integration with the default poll
    # configuration.
    yield (
        api.status_check.test("fuchsia_default")
        + api.properties(
            project="integration", remote="https://fuchsia.googlesource.com/integration"
        )
        + api.auto_roller.success()
        + mock_manifest_data
        + mock_log_data
    )

    # Test a successful roll of fuchsia into integration with the default poll
    # configuration, and include untracked files.
    yield (
        api.status_check.test("fuchsia_untracked__with_led")
        + api.properties(
            **{
                "project": "integration",
                "remote": "https://fuchsia.googlesource.com/integration",
                "commit_untracked_files": True,
                "$recipe_engine/led": {"led_run_id": "led/user_example.com/abc123"},
            }
        )
        + api.auto_roller.success()
        + mock_manifest_data
        + mock_log_data
    )

    # Test a no-op roll of fuchsia into integration with the default poll
    # configuration.
    yield (
        api.status_check.test("fuchsia_noop")
        + api.properties(
            project="integration", remote="https://fuchsia.googlesource.com/integration"
        )
        + api.step_data("check for no-op commit", api.raw_io.stream_output(""))
        + mock_manifest_data
        + mock_log_data
    )

    # Test a failure to roll fuchsia into integration because CQ failed. The
    # Commit-Queue label is unset at the first check during polling.
    yield (
        api.status_check.test("fuchsia_cq_failure", status="failure")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + api.auto_roller.failure()
    )

    yield (
        api.status_check.test("fuchsia_abandoned", status="failure")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + api.auto_roller.abandoned()
    )

    # Test a dry-run of the auto-roller for rolling fuchsia into integration. We
    # substitute in mock data for the first check that the CQ dry-run completed
    # by unsetting the CQ label to indicate that the CQ dry-run finished.
    yield (
        api.status_check.test("fuchsia_dry_run")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            dry_run=True,
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + api.auto_roller.dry_run_success()
        + mock_manifest_data
        + mock_log_data
    )

    yield (
        api.status_check.test("fuchsia_dry_run_failure", status="failure")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            dry_run=True,
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + api.auto_roller.dry_run_failure()
    )

    # If CQ removes the CQ+1 vote but doesn't post a comment with the dry run
    # status, it should cause an infra failure.
    yield (
        api.status_check.test("fuchsia_dry_run_no_comment", status="infra_failure")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            dry_run=True,
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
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
                            "tag": CQ_DRY_RUN_MESSAGE_TAG,
                        },
                    ],
                }
            ),
        )
    )

    yield (
        api.status_check.test("fuchsia_dry_run_two_checks")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            dry_run=True,
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + api.auto_roller.dry_run_incomplete(iteration=0)
        + api.auto_roller.dry_run_success(iteration=1)
        + mock_manifest_data
        + mock_log_data
    )

    # Test force-submitting the roll CL.
    yield (
        api.status_check.test("fuchsia_force_submit")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            force_submit=True,
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + mock_manifest_data
        + mock_log_data
    )

    yield (
        api.status_check.test("fuchsia_force_submit_dry_run")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            force_submit=True,
            dry_run=True,
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + mock_manifest_data
        + mock_log_data
    )

    yield (
        api.status_check.test("no_tryjobs")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            no_tryjobs=True,
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
        )
        + api.auto_roller.success()
        + mock_manifest_data
        + mock_log_data
    )

    def previous_dry_run_attempt_data(success):
        message = PASSED_DRY_RUN_MESSAGE if success else FAILED_DRY_RUN_MESSAGE
        return api.step_data(
            "check for identical roll",
            api.json.output(
                [
                    {
                        "_number": 456,
                        "status": "ABANDONED",
                        "labels": None,
                        "messages": [
                            {"message": message, "tag": CQ_DRY_RUN_MESSAGE_TAG},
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
        api.status_check.test("previous_dry_run_successful")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            dry_run=True,
        )
        + previous_dry_run_attempt_data(success=True)
        + mock_manifest_data
        + mock_log_data
    )

    # If a previous identical CL failed a CQ dry run, exit immediately without
    # retrying CQ and turn the build red.
    yield (
        api.status_check.test("previous_dry_run_failed", status="failure")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            dry_run=True,
        )
        + previous_dry_run_attempt_data(success=False)
    )

    # Test a failure to roll fuchsia because the auto-roller timed out. Sets the
    # poll_timeout to be very close to the poll_interval so only one loop is
    # made. Here, we substitute in mock data that indicates CQ is still running,
    # but since we only try once, we will time out.
    yield (
        api.status_check.test("fuchsia_timeout", status="failure")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=0.001,
            poll_timeout_secs=0.0015,
        )
        + api.auto_roller.timeout(iteration=0)
        + api.auto_roller.timeout(iteration=1)
    )

    # Test a successful roll of fuchsia that passes after the final loop
    # executes. We now check status after the last sleep in case the roll passed
    # at the last second. Otherwise this test is setup as fuchsia_timeout above.
    yield (
        api.status_check.test("fuchsia_pass_last_second")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=0.001,
            poll_timeout_secs=0.0015,
        )
        + api.auto_roller.timeout(iteration=0)
        + api.auto_roller.success(iteration=1)
        + mock_manifest_data
        + mock_log_data
    )

    # Test a successful roll of fuchsia with integral arguments to poll_*_secs.
    # This tests for any regression in supporting integral values for
    # polling-related properties.
    yield (
        api.status_check.test("fuchsia_integral_poll_secs")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=1,
            poll_timeout_secs=1,
        )
        + api.auto_roller.success()
        + mock_manifest_data
        + mock_log_data
    )

    # If we find a previous roll with the same diff that has been abandoned, we
    # should restore it and retry CQ.
    yield (
        api.status_check.test("fuchsia_existing_roll")
        + api.properties(
            project="integration", remote="https://fuchsia.googlesource.com/integration"
        )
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
        + mock_manifest_data
        + mock_log_data
    )

    # If we find a previous roll CL with the same diff that's merged, we should
    # calculate a new Change-Id to avoid a collision.
    yield (
        api.status_check.test("fuchsia_existing_roll_merged")
        + api.properties(
            project="integration", remote="https://fuchsia.googlesource.com/integration"
        )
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
        + mock_manifest_data
        + mock_log_data
    )

    # If we detect a previous identical roll CL that is still open, we should
    # attempt to re-CQ it.
    yield (
        api.status_check.test("fuchsia_existing_roll_not_abandoned")
        + api.properties(
            project="integration", remote="https://fuchsia.googlesource.com/integration"
        )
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
        + mock_manifest_data
        + mock_log_data
    )

    # Set extra labels on push, and wait for extra labels at end.
    yield (
        api.status_check.test("test-extra-labels")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
            labels_to_set={"Trigger": 1},
            labels_to_wait_on=("Verified",),
        )
        + api.auto_roller.success(
            labels={"Verified": {"approved": {}}, "Commit-Queue": {},}
        )
        + mock_manifest_data
        + mock_log_data
    )

    # Rejected extra label.
    yield (
        api.status_check.test("test-extra-labels-rejected", status="failure")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
            labels_to_set={"Trigger": 1},
            labels_to_wait_on=("Verified",),
        )
        + api.auto_roller.failure(
            labels={"Verified": {"rejected": {}}, "Commit-Queue": {},}
        )
    )

    # No Commit-Queue label on target repository.
    yield (
        api.status_check.test("no-commit-queue")
        + api.properties(
            project="integration",
            remote="https://fuchsia.googlesource.com/integration",
            poll_interval_secs=0.001,
            poll_timeout_secs=0.1,
            labels_to_set={"Commit-Queue": 0},
            labels_to_wait_on=("Verified",),
        )
        # Not looking for failure but without CQ failure and success look the
        # same.
        + api.auto_roller.timeout(labels={"Verified": {}}, iteration=0)
        + api.auto_roller.failure(labels={"Verified": {"approved": {}}}, iteration=1)
        + mock_manifest_data
        + mock_log_data
    )
