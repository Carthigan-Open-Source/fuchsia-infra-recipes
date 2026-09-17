# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cipd_util as cipd_util_module,
    git as git_module,
)
from RECIPE_MODULES.recipe_engine import context as context_module, step as step_module

from .api import UploaderUtilApi as API
from .test_api import UploaderUtilTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    cipd_util: cipd_util_module.API
    context: context_module.API
    git: git_module.API
    step: step_module.API


__all__ = ["API", "DEPS", "TEST_API"]
