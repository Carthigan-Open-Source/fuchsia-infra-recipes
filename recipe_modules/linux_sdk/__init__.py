# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import cipd_ensure as cipd_ensure_module
from RECIPE_MODULES.recipe_engine import platform as platform_module

from .api import LinuxSDKApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd_ensure: cipd_ensure_module.API
    platform: platform_module.API


__all__ = ["API", "DEPS"]
