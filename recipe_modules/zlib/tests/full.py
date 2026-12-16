# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    platform_util as platform_util_module,
    zlib as zlib_module,
)
from RECIPE_MODULES.recipe_engine import path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    path: path_module.API
    platform_util: platform_util_module.API
    zlib: zlib_module.API


def RunSteps(api: DEPS) -> None:
    api.zlib.build(
        cmake_extra_args=["-CMAKE_ARG=foo"],
        platform=api.platform_util.host,
        install_dir=api.path.start_dir / "install",
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
