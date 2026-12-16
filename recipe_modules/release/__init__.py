# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    buildsetlookup as buildsetlookup_module,
    git as git_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    raw_io as raw_io_module,
    step as step_module,
)

from .api import ReleaseApi as API
from .test_api import ReleaseTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildsetlookup: buildsetlookup_module.API
    context: context_module.API
    file: file_module.API
    git: git_module.API
    raw_io: raw_io_module.API
    step: step_module.API


__all__ = ["API", "DEPS", "TEST_API"]
