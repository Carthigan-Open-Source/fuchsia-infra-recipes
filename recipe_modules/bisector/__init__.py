# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from PB.recipe_modules.fuchsia.bisector.properties import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    builder_state as builder_state_module,
    builder_status as builder_status_module,
    gerrit as gerrit_module,
    gitiles as gitiles_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    defer as defer_module,
    luci_config as luci_config_module,
    properties as properties_module,
    random as random_module,
    step as step_module,
    time as time_module,
)

from .api import BisectorApi as API
from .test_api import BisectorTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    builder_state: builder_state_module.API
    builder_status: builder_status_module.API
    defer: defer_module.API
    gerrit: gerrit_module.API
    gitiles: gitiles_module.API
    luci_config: luci_config_module.API
    properties: properties_module.API
    random: random_module.API
    step: step_module.API
    time: time_module.API


PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES", "TEST_API"]
