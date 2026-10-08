# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for voting Dependency_Satisfied +1 on CLs which has all their dependencies submitted."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.gerrit_dependency_satisfy import InputProperties

from RECIPE_MODULES.fuchsia import (
    gerrit_dependency_satisfy as gerrit_dependency_satisfy_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit_dependency_satisfy: gerrit_dependency_satisfy_module.API
    raw_result: raw_result_module.API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    return api.gerrit_dependency_satisfy(
        opts=props.gerrit_dependency_satisfy_options,
        dry_run=props.dry_run,
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("default")
