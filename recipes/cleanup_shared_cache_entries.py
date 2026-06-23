# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipes.fuchsia.cleanup_shared_cache_entries import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/gce_disk_manager",
    "fuchsia/raw_result",
    "recipe_engine/properties",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api, props):
    api.gce_disk_manager.delete_old_cache_entries(
        "delete old cache entries",
        projects=props.projects,
        zones=props.zones,
    )


def GenTests(api):
    yield (
        api.test("basic")
        + api.properties(
            projects=["project-a", "project-b"],
            zones=["zone-a", "zone-b"],
        )
    )

    yield (
        api.test("only_projects")
        + api.properties(
            projects=["project-a", "project-b"],
        )
    )
