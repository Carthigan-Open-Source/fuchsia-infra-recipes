# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    cmake as cmake_module,
    git as git_module,
    git_checkout as git_checkout_module,
    make as make_module,
    ninja as ninja_module,
    platform_util as platform_util_module,
    toolchain as toolchain_module,
)
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    step as step_module,
)

from .api import Toolchain3PLibsApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd: cipd_module.API
    cmake: cmake_module.API
    context: context_module.API
    file: file_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    make: make_module.API
    ninja: ninja_module.API
    path: path_module.API
    platform: platform_module.API
    platform_util: platform_util_module.API
    step: step_module.API
    toolchain: toolchain_module.API


__all__ = ["API", "DEPS"]
