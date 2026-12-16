# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.cleanup_shared_cache_entries import InputProperties

from RECIPE_MODULES.fuchsia import (
    gce_disk_manager as gce_disk_manager_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gce_disk_manager: gce_disk_manager_module.API
    raw_result: raw_result_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    api.gce_disk_manager.delete_old_cache_entries(
        "delete old cache entries",
        projects=props.projects,
        zones=props.zones,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.properties(
            InputProperties(
                projects=["project-a", "project-b"],
                zones=["zone-a", "zone-b"],
            )
        )
    )

    yield (
        api.test("only_projects")
        + api.properties(
            InputProperties(
                projects=["project-a", "project-b"],
            )
        )
    )
