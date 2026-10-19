# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gerrit as gerrit_module,
    git as git_module,
    sso as sso_module,
    utils as utils_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    json as json_module,
    led as led_module,
    properties as properties_module,
    random as random_module,
    raw_io as raw_io_module,
    resultdb as resultdb_module,
    step as step_module,
    time as time_module,
)

from .api import AutoRollerApi as API
from .test_api import AutoRollerTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    context: context_module.API
    gerrit: gerrit_module.API
    git: git_module.API
    json: json_module.API
    led: led_module.API
    properties: properties_module.API
    random: random_module.API
    raw_io: raw_io_module.API
    resultdb: resultdb_module.API
    sso: sso_module.API
    step: step_module.API
    time: time_module.API
    utils: utils_module.API


__all__ = ["API", "DEPS", "TEST_API"]
