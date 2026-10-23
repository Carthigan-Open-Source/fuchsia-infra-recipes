# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import utils as utils_module
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    futures as futures_module,
    path as path_module,
    step as step_module,
    swarming as swarming_module,
)

from .api import RetrySwarmingApi as API
from .test_api import FuchsiaSwarmingRetryTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    futures: futures_module.API
    path: path_module.API
    step: step_module.API
    swarming: swarming_module.API
    utils: utils_module.API


__all__ = ["API", "DEPS", "TEST_API"]
