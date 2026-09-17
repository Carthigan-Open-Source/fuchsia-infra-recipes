# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for running Dev vs Prod Safety Gating checks."""

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import raw_result as raw_result_module
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    raw_result: raw_result_module.API


@wrap_run_steps
def RunSteps(api: DEPS):
    pass


def GenTests(api: recipe_test_api.RecipeTestApi):
    yield api.test("basic")
