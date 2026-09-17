# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import go as go_module
from RECIPE_MODULES.recipe_engine import platform as platform_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    go: go_module.API
    platform: platform_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    platform: platform_module.TEST_API


def RunSteps(api: DEPS):
    api.go.build(["./..."])
    api.go.test(["./..."])
    api.go.list(["-f", "{{ .ImportPath }}"])
    api.go.install(["./..."])


def GenTests(api: TEST_DEPS):
    yield api.test("basic") + api.platform("linux", 64)
