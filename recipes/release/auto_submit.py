# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for auto-submitting eligible changes on release branches. See
go/change-control-in-gerrit."""

from google.protobuf import json_format

from PB.recipes.fuchsia.release.auto_submit import InputProperties
from PB.recipes.fuchsia.release.cherry_pick import (
    InputProperties as CherryPickProperties,
)

DEPS = [
    "fuchsia/gerrit_auto_submit",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    for gerrit_host in props.gerrit_hosts:
        submit_eligible(
            api,
            gerrit_host,
            props.dry_run,
            props.submission_builder,
        )


def submit_eligible(api, gerrit_host, dry_run, submission_builder):
    with api.step.nest("get eligible"):
        changes = api.gerrit_auto_submit.get_eligible_changes(
            gerrit_host,
            "Release-Approval",
            max_attempts=1,
        )
    # For now, handle submission sequentially to avoid races. This could be
    # parallelized across branches in the future.
    for change in changes:
        with api.step.nest("submit change %s" % change["_number"]):
            cherry_pick_properties = CherryPickProperties(
                changes=[
                    CherryPickProperties.ChangeInfo(
                        revision=change["current_revision"],
                        change_id=str(change["_number"]),
                        change_url="https://%s/c/%s/+/%s"
                        % (
                            gerrit_host,
                            change["project"],
                            change["_number"],
                        ),
                    ),
                ],
                target_project=change["project"],
                target_remote=gerrit_host.replace("-review", ""),
                target_branch=change["branch"],
                # TODO(fxbug.dev/105915): Rename cherry_pick.proto dryrun
                # property to dry_run for consistency.
                dryrun=dry_run,
                # TODO(fxbug.dev/105915): Forward along the bug number from
                # the commit message.
                bug="105915",
            )
            request = api.buildbucket.schedule_request(
                submission_builder,
                properties=json_format.MessageToDict(cherry_pick_properties),
            )
            api.buildbucket.run([request])


def GenTests(api):
    yield (
        api.status_check.test("basic")
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.properties(
            gerrit_hosts=["https://fuchsia-review.googlesource.com"],
            submission_builder="auto-submit-cherry-pick",
        )
    )
