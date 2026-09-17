# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import git as git_module, python3 as python3_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cas as cas_module,
    cipd as cipd_module,
    file as file_module,
    json as json_module,
    path as path_module,
    platform as platform_module,
    raw_io as raw_io_module,
    scheduler as scheduler_module,
    step as step_module,
    swarming as swarming_module,
)

from .api import ToolchainApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    cas: cas_module.API
    cipd: cipd_module.API
    file: file_module.API
    git: git_module.API
    json: json_module.API
    path: path_module.API
    platform: platform_module.API
    python3: python3_module.API
    raw_io: raw_io_module.API
    scheduler: scheduler_module.API
    step: step_module.API
    swarming: swarming_module.API


__all__ = ["API", "DEPS"]
