# Copyright 2019 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    raw_io as raw_io_module,
    step as step_module,
)

from .api import DockerApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    file: file_module.API
    path: path_module.API
    platform: platform_module.API
    raw_io: raw_io_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
