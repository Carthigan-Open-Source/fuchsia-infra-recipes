# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import lkg as lkg_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    lkg: lkg_module.API


def RunSteps(api: DEPS):
    gitiles_ref = "refs/heads/foo"
    api.lkg.revision(
        "get lkgr",
        builders=[
            "fuchsia/global.ci/core.x64-debug",
            "fuchsia/global.ci/core.x64-release",
        ],
        gitiles_ref=gitiles_ref,
        test_data="foobar",
    )
    api.lkg.build(
        "get lkgb",
        builder="fuchsia/global.ci/core.x64-release",
        gitiles_ref=gitiles_ref,
        test_data="123456",
    )


def GenTests(api: recipe_test_api.RecipeTestApi):
    yield api.test("basic")
