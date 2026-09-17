# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from PB.recipe_modules.fuchsia.sso.properties import InputProperties

from RECIPE_MODULES.fuchsia import git as git_module
from RECIPE_MODULES.recipe_engine import step as step_module

from .api import SSOApi as API
from .test_api import SsoTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    git: git_module.API
    step: step_module.API


PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES", "TEST_API"]
