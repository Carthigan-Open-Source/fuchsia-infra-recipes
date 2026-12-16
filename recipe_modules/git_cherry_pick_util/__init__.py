# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import git as git_module
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    raw_io as raw_io_module,
    step as step_module,
)

from .api import GitCherryPickApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    git: git_module.API
    raw_io: raw_io_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
