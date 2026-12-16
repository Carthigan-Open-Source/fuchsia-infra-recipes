# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gcloud as gcloud_module,
    git as git_module,
    gitiles as gitiles_module,
    sso as sso_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    file as file_module,
    path as path_module,
    raw_io as raw_io_module,
    step as step_module,
    time as time_module,
)

from .api import BakingDelayApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    file: file_module.API
    gcloud: gcloud_module.API
    git: git_module.API
    gitiles: gitiles_module.API
    path: path_module.API
    raw_io: raw_io_module.API
    sso: sso_module.API
    step: step_module.API
    time: time_module.API


__all__ = ["API", "DEPS"]
