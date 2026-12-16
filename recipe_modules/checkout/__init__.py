# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from PB.recipe_modules.fuchsia.checkout.properties import InputProperties

from RECIPE_MODULES.fuchsia import (
    cache as cache_module,
    cas_util as cas_util_module,
    gerrit as gerrit_module,
    gerrit_dependency_satisfy as gerrit_dependency_satisfy_module,
    git as git_module,
    gsutil as gsutil_module,
    jiri as jiri_module,
    release as release_module,
    sso as sso_module,
    utils as utils_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    commit_position as commit_position_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    platform as platform_module,
    raw_io as raw_io_module,
    resultdb as resultdb_module,
    step as step_module,
    time as time_module,
)

from .api import CheckoutApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    cache: cache_module.API
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    commit_position: commit_position_module.API
    context: context_module.API
    file: file_module.API
    gerrit: gerrit_module.API
    gerrit_dependency_satisfy: gerrit_dependency_satisfy_module.API
    git: git_module.API
    gsutil: gsutil_module.API
    jiri: jiri_module.API
    json: json_module.API
    path: path_module.API
    platform: platform_module.API
    raw_io: raw_io_module.API
    release: release_module.API
    resultdb: resultdb_module.API
    sso: sso_module.API
    step: step_module.API
    time: time_module.API
    utils: utils_module.API


PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES"]
