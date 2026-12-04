# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import utils as utils_module
from RECIPE_MODULES.recipe_engine import (
    cas as cas_module,
    cipd as cipd_module,
    step as step_module,
)

from .api import CasUtilApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cas: cas_module.API
    cipd: cipd_module.API
    step: step_module.API
    utils: utils_module.API


__all__ = ["API", "DEPS"]
