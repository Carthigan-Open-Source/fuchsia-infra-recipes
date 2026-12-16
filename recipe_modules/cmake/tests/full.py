# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import cmake as cmake_module
from RECIPE_MODULES.recipe_engine import path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cmake: cmake_module.API
    path: path_module.API


def RunSteps(api: DEPS) -> None:
    api.cmake.build_with_ninja(
        src_dir=api.path.start_dir / "src",
        build_type="Release",
        cache=api.path.start_dir.joinpath("src", "Cache.cmake"),
        cache_entries=["CMAKE_INSTALL_PREFIX=/usr"],
        build_dir=api.path.start_dir / "build",
        install_dir=api.path.start_dir / "install",
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
