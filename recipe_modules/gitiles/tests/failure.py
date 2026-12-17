# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import gitiles as gitiles_module
from RECIPE_MODULES.recipe_engine import assertions as assertions_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    assertions: assertions_module.API
    gitiles: gitiles_module.API


def RunSteps(api: DEPS) -> None:
    with api.assertions.assertRaises(api.gitiles.GitilesError) as cm:
        api.gitiles.log("https://fuchsia.googlesource.com/fuchsia", "main")
    # Re-raise so the test also verifies the engine treats it as INFRA_FAILURE.
    raise cm.exception


def GenTests(
    api: recipe_test_api.RecipeTestApi,
) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("log_failure", status="INFRA_FAILURE")
        + api.step_data("gitiles log: main", retcode=1)
        + api.post_process(post_process.DropExpectation)
    )
