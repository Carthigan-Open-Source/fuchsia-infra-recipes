# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    file as file_module,
    path as path_module,
    step as step_module,
)

from .api import GCEApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    cipd: cipd_module.API
    file: file_module.API
    path: path_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
