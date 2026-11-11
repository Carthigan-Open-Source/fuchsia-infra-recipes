# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for auto-submitting eligible changes on release branches. See
go/change-control-in-gerrit."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from google.protobuf import json_format

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.release.auto_submit import InputProperties
from PB.recipes.fuchsia.release.cherry_pick import (
    InputProperties as CherryPickProperties,
)

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gerrit_auto_submit as gerrit_auto_submit_module,
    raw_result as raw_result_module,
    release as release_module,
    utils as utils_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.fuchsia.utils import pluralize
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    gerrit_auto_submit: gerrit_auto_submit_module.API
    raw_result: raw_result_module.API
    release: release_module.API
    step: step_module.API
    utils: utils_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    gerrit_auto_submit: gerrit_auto_submit_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    changes = []
    for gerrit_host in props.gerrit_hosts:
        with api.step.nest("get eligible"):
            changes_for_host = api.gerrit_auto_submit.get_eligible_changes(
                gerrit_host,
                "Release-Approval",
            )
            for change in changes_for_host:
                # The cherry-pick builder has already told the author that
                # this patchset can't be cherry-picked; retrying would just
                # fail the same way.
                if has_current_patchset_tag(
                    change, api.release.CHERRY_PICK_WRONG_REPO_TAG
                ):
                    api.step.empty(
                        f"skip {change['_number']}",
                        step_text="uploaded to the wrong repository",
                    )
                else:
                    changes.append((gerrit_host, change))

    cherry_pick_builds = []

    # For now, handle submission sequentially to avoid races. This could be
    # parallelized across branches in the future.
    for gerrit_host, change in changes:
        with api.step.nest(f"submit change {change['_number']}"):
            cherry_pick_properties = CherryPickProperties(
                changes=[
                    CherryPickProperties.ChangeInfo(
                        revision=change["current_revision"],
                        change_id=str(change["_number"]),
                        change_url=f"https://{gerrit_host}/c/{change['project']}/+/{change['_number']}",
                    ),
                ],
                target_project=change["project"],
                target_remote=f"https://{gerrit_host.replace('-review', '')}/{change['project']}",
                target_branch=change["branch"],
                # TODO(fxbug.dev/105915): Rename cherry_pick.proto dryrun
                # property to dry_run for consistency.
                dryrun=props.dry_run,
            )
            request = api.buildbucket.schedule_request(
                props.submission_builder,
                properties=json_format.MessageToDict(
                    cherry_pick_properties, preserving_proto_field_name=True
                ),
            )
            cherry_pick_builds.extend(api.buildbucket.run([request]))

    # Failures caused by a problem with the change itself have already been
    # reported to the change's author, so they shouldn't fail this build.
    user_error_builds, other_builds = [], []
    for b in cherry_pick_builds:
        if b.status == common_pb2.FAILURE and (
            api.release.USER_ERROR_PROPERTY in b.output.properties
        ):
            user_error_builds.append(b)
        else:
            other_builds.append(b)
    if user_error_builds:
        api.buildbucket_util.display_builds("rejected cherry-picks", user_error_builds)
    api.buildbucket_util.display_builds(
        "cherry-pick builds", other_builds, raise_on_failure=True
    )

    return RawResult(
        summary_markdown=f"cherry-picked {pluralize('change', other_builds)}",
        status=common_pb2.SUCCESS,
    )


def has_current_patchset_tag(change: dict[str, Any], tag: str) -> bool:
    # Unlike `api.gerrit.latest_patchset_has_message_tag()`, this works with
    # change query results, which have no `current_revision_number`.
    patchset = change["revisions"][change["current_revision"]]["_number"]
    return any(
        m.get("tag") == tag and m.get("_revision_number") == patchset
        for m in change.get("messages", [])
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    properties = api.properties(
        InputProperties(
            gerrit_hosts=["fuchsia-review.googlesource.com"],
            submission_builder="auto-submit-cherry-pick",
        )
    )

    yield (
        api.test("basic")
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + properties
    )

    # A cherry-pick that fails because of a problem with the change itself
    # shouldn't fail the build.
    user_error_build = build_pb2.Build(
        id=8922054662172514000, status=common_pb2.FAILURE
    )
    user_error_build.output.properties["user_error"] = True
    yield (
        api.test("user_error")
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + properties
        + api.buildbucket.simulated_collect_output(
            [user_error_build],
            step_name="submit change 3965.buildbucket.run.collect",
        )
        + api.post_process(post_process.MustRun, "rejected cherry-picks")
        + api.post_process(post_process.DropExpectation)
    )

    # Once the author has been told that the change can't be cherry-picked,
    # don't retry it.
    yield (
        api.test("already_rejected")
        + api.gerrit_auto_submit.changes_query_test_data(
            messages=[
                {
                    "tag": "autogenerated:cherry-pick-wrong-repo",
                    "_revision_number": 1,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + properties
        + api.post_process(post_process.MustRun, "get eligible.skip 3965")
        + api.post_process(post_process.DoesNotRun, "submit change 3965")
        + api.post_process(post_process.DropExpectation)
    )

    # A new patchset might have been uploaded to the right repository.
    yield (
        api.test("rejected_old_patchset")
        + api.gerrit_auto_submit.changes_query_test_data(
            messages=[
                {
                    "tag": "autogenerated:cherry-pick-wrong-repo",
                    "_revision_number": 0,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + properties
        + api.post_process(post_process.MustRun, "submit change 3965")
        + api.post_process(post_process.DropExpectation)
    )
