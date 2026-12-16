# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    git as git_module,
    jiri as jiri_module,
    sso as sso_module,
)
from RECIPE_MODULES.recipe_engine import step as step_module

from .api import JiriPinApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    git: git_module.API
    jiri: jiri_module.API
    sso: sso_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
