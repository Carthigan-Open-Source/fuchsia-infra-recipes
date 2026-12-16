# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    cmake as cmake_module,
    git_checkout as git_checkout_module,
)

from .api import ZlibApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cmake: cmake_module.API
    git_checkout: git_checkout_module.API


__all__ = ["API", "DEPS"]
