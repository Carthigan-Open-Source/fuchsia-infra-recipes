# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    file as file_module,
    path as path_module,
    runtime as runtime_module,
    step as step_module,
)

from .api import CacheApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    file: file_module.API
    path: path_module.API
    runtime: runtime_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
