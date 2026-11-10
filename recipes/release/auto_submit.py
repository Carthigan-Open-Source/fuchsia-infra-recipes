# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for auto-submitting eligible changes on release branches. See
go/change-control-in-gerrit."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from google.protobuf import json_format

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.release.auto_submit import InputProperties
from PB.recipes.fuchsia.release.cherry_pick import (
    InputProperties as CherryPickProperties,
)

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gerrit_auto_submit as gerrit_auto_submit_module,
    raw_result as raw_result_module,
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
    step: step_module.API
    utils: utils_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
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
            changes.extend([(gerrit_host, c) for c in changes_for_host])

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

    api.buildbucket_util.display_builds(
        "cherry-pick builds", cherry_pick_builds, raise_on_failure=True
    )

    return RawResult(
        summary_markdown=f"cherry-picked {pluralize('change', changes)}",
        status=common_pb2.SUCCESS,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.properties(
            InputProperties(
                gerrit_hosts=["fuchsia-review.googlesource.com"],
                submission_builder="auto-submit-cherry-pick",
            )
        )
    )
