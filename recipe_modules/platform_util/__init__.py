# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.recipe_engine import platform as platform_module

from .api import PlatformUtilApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    platform: platform_module.API


__all__ = ["API", "DEPS"]
