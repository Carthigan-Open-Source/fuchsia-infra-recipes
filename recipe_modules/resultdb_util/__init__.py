# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    resultdb as resultdb_module,
    step as step_module,
)

from .api import ResultDBUtilApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    context: context_module.API
    file: file_module.API
    resultdb: resultdb_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
