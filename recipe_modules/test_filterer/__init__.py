# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import testsharder as testsharder_module
from RECIPE_MODULES.recipe_engine import (
    json as json_module,
    step as step_module,
    swarming as swarming_module,
)

from .api import TestFiltererApi as API
from .test_api import TestFiltererTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    json: json_module.API
    step: step_module.API
    swarming: swarming_module.API
    testsharder: testsharder_module.API


__all__ = ["API", "DEPS", "TEST_API"]
