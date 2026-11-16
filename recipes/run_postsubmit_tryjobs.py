# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for triggering builders required by ci in presubmit."""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.recipes.fuchsia.run_postsubmit_tryjobs import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cl_util as cl_util_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    cl_util: cl_util_module.API
    raw_result: raw_result_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    gerrit_change = api.buildbucket.build.input.gerrit_changes[0]
    rpt_builder_names = api.cl_util.get_postsubmit_tryjobs(
        change_id=str(gerrit_change.change),
        host=gerrit_change.host,
        project=gerrit_change.project,
        trigger_all_presubmit=props.trigger_all_presubmit,
    )

    build_only_canary_builders = []
    other_builders = []
    i = 0
    for full_name in rpt_builder_names:
        if "-build_only" in full_name and i < 3:
            build_only_canary_builders.append(full_name)
            i += 1
        else:
            other_builders.append(full_name)

    schedule_collect_display(api, build_only_canary_builders, "build_only_canary")
    schedule_collect_display(api, other_builders, "others")


def schedule_collect_display(
    api: DEPS, builder_names: Iterable[str], step_suffix: str
) -> dict[int, build_pb2.Build]:
    reqs = []
    for full_name in builder_names:
        project, bucket, builder = full_name.split("/")
        reqs.append(
            api.buildbucket.schedule_request(
                builder=builder,
                project=project,
                bucket=bucket,
                can_outlive_parent=False,
                tags=api.buildbucket.tags(**{"skip-retry-in-gerrit": "subbuild"}),
            )
        )
    scheduled_builds = api.buildbucket.schedule(
        reqs,
        include_sub_invs=False,
        step_name=f"launch postsubmit builders {step_suffix}",
    )
    collected_builds = api.buildbucket.collect_builds(
        build_ids=[b.id for b in scheduled_builds],
        timeout=datetime.timedelta(hours=24),
        fields=api.buildbucket.DEFAULT_FIELDS.union({"summary_markdown"}),
        step_name=f"collect postsubmit builds {step_suffix}",
    )
    api.buildbucket_util.display_builds(
        step_name=f"display postsubmit subbuilds {step_suffix}",
        builds=collected_builds.values(),
        raise_on_failure=True,
    )
    return collected_builds


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties() -> recipe_test_api.TestData:
        return api.properties(
            trigger_all_presubmit=False,
        )

    yield (
        api.buildbucket_util.test("basic", tryjob=True)
        + properties()
        + api.step_data(
            "fetch required postsubmit builders",
            api.json.output(
                {
                    "builders": [
                        "project/bucket/foo",
                        "project/bucket/bar-build_only",
                        "other-project/other-bucket/baz",
                    ]
                }
            ),
        )
    )
