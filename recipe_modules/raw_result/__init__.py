# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import bisector as bisector_module

from .api import RawResultApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bisector: bisector_module.API


__all__ = ["API", "DEPS"]
