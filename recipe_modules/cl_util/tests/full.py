# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import cl_util as cl_util_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cl_util: cl_util_module.API


def RunSteps(api: DEPS):
    api.cl_util.get_postsubmit_tryjobs(
        change_id="704503",
        host="fuchsia-review.googlesource.com",
        project="infra/infra",
        trigger_all_presubmit=True,
    )


def GenTests(api: recipe_test_api.RecipeTestApi):
    yield api.test("basic")
