# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for triggering builders required by ci in presubmit."""

import datetime

from PB.recipes.fuchsia.run_postsubmit_tryjobs import InputProperties

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cl_util",
    "recipe_engine/buildbucket",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    gerrit_change = api.buildbucket.build.input.gerrit_changes[0]
    rpt_builder_names = api.cl_util.get_postsubmit_tryjobs(
        change_id=str(gerrit_change.change),
        host=gerrit_change.host,
        project=gerrit_change.project,
        trigger_all_presubmit=props.trigger_all_presubmit,
    )

    with api.step.nest("launch postsubmit builders"):
        reqs = []
        for full_name in rpt_builder_names:
            project, bucket, builder = full_name.split("/")
            reqs.append(
                api.buildbucket.schedule_request(
                    builder=builder,
                    project=project,
                    bucket=bucket,
                )
            )
        rpt_builds = api.buildbucket.schedule(reqs)

    with api.step.nest("collect postsubmit builds"):
        rpt_builds = api.buildbucket.collect_builds(
            build_ids=[b.id for b in rpt_builds],
            timeout=datetime.timedelta(hours=24),
            fields=api.buildbucket.DEFAULT_FIELDS.union({"summary_markdown"}),
        )

    # Display postsubmit builds status and show failures on UI, if any.
    api.buildbucket_util.display_builds(
        step_name="display postsubmit subbuilds",
        builds=rpt_builds.values(),
        raise_on_failure=True,
    )


def GenTests(api):
    def properties():
        return api.properties(
            trigger_all_presubmit=False,
        )

    yield (api.buildbucket_util.test("basic", tryjob=True) + properties())
