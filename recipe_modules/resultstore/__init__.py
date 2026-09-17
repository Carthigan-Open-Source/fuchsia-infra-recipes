# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from PB.recipe_modules.fuchsia.resultstore.properties import InputProperties

from RECIPE_MODULES.recipe_engine import context as context_module, file as file_module

from .api import ResultStoreApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    file: file_module.API


PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES"]
