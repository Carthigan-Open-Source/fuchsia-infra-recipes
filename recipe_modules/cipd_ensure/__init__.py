# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    file as file_module,
    futures as futures_module,
    proto as proto_module,
    step as step_module,
)

from .api import CIPDEnsureApi as API
from .test_api import CIPDEnsureTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd: cipd_module.API
    file: file_module.API
    futures: futures_module.API
    proto: proto_module.API
    step: step_module.API


__all__ = ["API", "DEPS", "TEST_API"]
