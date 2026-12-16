# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    cipd_ensure as cipd_ensure_module,
    git as git_module,
    sso as sso_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    raw_io as raw_io_module,
    step as step_module,
)

from .api import RepoApi as API
from .test_api import RepoTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    cipd_ensure: cipd_ensure_module.API
    context: context_module.API
    file: file_module.API
    git: git_module.API
    raw_io: raw_io_module.API
    sso: sso_module.API
    step: step_module.API


__all__ = ["API", "DEPS", "TEST_API"]
