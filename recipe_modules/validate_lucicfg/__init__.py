# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    utils as utils_module,
)
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    defer as defer_module,
    file as file_module,
    luci_config as luci_config_module,
    path as path_module,
    raw_io as raw_io_module,
    step as step_module,
)

from .api import ValidateLucicfgApi as API
from .test_api import ValidateLucicfgTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    cipd: cipd_module.API
    context: context_module.API
    defer: defer_module.API
    file: file_module.API
    luci_config: luci_config_module.API
    path: path_module.API
    raw_io: raw_io_module.API
    step: step_module.API
    utils: utils_module.API


__all__ = ["API", "DEPS", "TEST_API"]
