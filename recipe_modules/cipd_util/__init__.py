# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
)
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    step as step_module,
)

from .api import CIPDUtilApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    file: file_module.API
    path: path_module.API
    platform: platform_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
