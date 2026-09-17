# Copyright 2022 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.recipe_engine import json as json_module, step as step_module

from .api import TomlApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    json: json_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
