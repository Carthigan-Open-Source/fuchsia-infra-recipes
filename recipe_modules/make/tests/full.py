# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import make as make_module
from RECIPE_MODULES.recipe_engine import path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    make: make_module.API
    path: path_module.API


def RunSteps(api: DEPS) -> None:
    api.make(
        step_name="run make",
        build_dir=api.path.start_dir / "out",
        args=["-j8"],
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")

    yield api.test("fail", status="FAILURE") + api.step_data("run make", retcode=1)
