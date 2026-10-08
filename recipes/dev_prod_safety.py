# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for running Dev vs Prod Safety Gating checks."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import raw_result as raw_result_module
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import step as step_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    raw_result: raw_result_module.API
    step: step_module.API


@wrap_run_steps
def RunSteps(api: DEPS) -> None:
    runner_test_py = api.resource("dev_prod_safety_runner_test.py")
    runner_spec = api.resource("dev_prod_safety_runner.vpython3")

    api.step(
        "Run Dev-vs-Prod unit tests",
        [
            "vpython3",
            "-vpython-spec",
            runner_spec,
            runner_test_py,
            "-v",
        ],
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
