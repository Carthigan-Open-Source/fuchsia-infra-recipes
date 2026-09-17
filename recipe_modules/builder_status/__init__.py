# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import buildbucket_util as buildbucket_util_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    luci_config as luci_config_module,
)

from .api import BuilderStatusApi as API
from .test_api import BuilderStatusTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    luci_config: luci_config_module.API


__all__ = ["API", "DEPS", "TEST_API"]
