# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    buildbucket_util as buildbucket_util_module,
    cipd_ensure as cipd_ensure_module,
    git_checkout as git_checkout_module,
    utils as utils_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    json as json_module,
    step as step_module,
    time as time_module,
)

from .api import PresubmitUtilApi as API
from .test_api import PresubmitUtilTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    cipd_ensure: cipd_ensure_module.API
    context: context_module.API
    git_checkout: git_checkout_module.API
    json: json_module.API
    step: step_module.API
    time: time_module.API
    utils: utils_module.API


__all__ = ["API", "DEPS", "TEST_API"]
