# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from PB.recipe_modules.fuchsia.recipe_testing.properties import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gerrit as gerrit_module,
    git as git_module,
    gitiles as gitiles_module,
    subbuild as subbuild_module,
    utils as utils_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    json as json_module,
    led as led_module,
    luci_config as luci_config_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
    time as time_module,
)

from .api import RecipeTestingApi as API
from .test_api import RecipeTestingTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    context: context_module.API
    file: file_module.API
    gerrit: gerrit_module.API
    git: git_module.API
    gitiles: gitiles_module.API
    json: json_module.API
    led: led_module.API
    luci_config: luci_config_module.API
    path: path_module.API
    properties: properties_module.API
    raw_io: raw_io_module.API
    step: step_module.API
    subbuild: subbuild_module.API
    time: time_module.API
    utils: utils_module.API


PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES", "TEST_API"]
