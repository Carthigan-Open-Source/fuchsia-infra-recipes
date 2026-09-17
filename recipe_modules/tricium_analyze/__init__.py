# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    gerrit as gerrit_module,
    git as git_module,
    python3 as python3_module,
    yaml as yaml_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    defer as defer_module,
    file as file_module,
    findings as findings_module,
    json as json_module,
    path as path_module,
    raw_io as raw_io_module,
    step as step_module,
    tricium as tricium_module,
)

from .api import TriciumAnalyzeApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    context: context_module.API
    defer: defer_module.API
    file: file_module.API
    findings: findings_module.API
    gerrit: gerrit_module.API
    git: git_module.API
    json: json_module.API
    path: path_module.API
    python3: python3_module.API
    raw_io: raw_io_module.API
    step: step_module.API
    tricium: tricium_module.API
    yaml: yaml_module.API


__all__ = ["API", "DEPS"]
