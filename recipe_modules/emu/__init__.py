# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from .api import EmuApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    pass


__all__ = ["API", "DEPS"]
