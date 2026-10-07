# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import python3 as python3_module
from RECIPE_MODULES.recipe_engine import (
    path as path_module,
    platform as platform_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    path: path_module.API
    python3: python3_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    platform: platform_module.TEST_API


def RunSteps(api: DEPS) -> None:
    api.python3("run script.py", [api.path.start_dir / "script.py"])


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
    yield api.test("windows") + api.platform.name("win")
