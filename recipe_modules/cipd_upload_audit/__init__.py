# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    builder_state as builder_state_module,
    python3 as python3_module,
)
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    json as json_module,
    step as step_module,
    time as time_module,
)

from .api import CipdUploadAuditApi as API
from .test_api import CipdUploadAuditTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    builder_state: builder_state_module.API
    cipd: cipd_module.API
    json: json_module.API
    python3: python3_module.API
    step: step_module.API
    time: time_module.API


__all__ = ["API", "DEPS", "TEST_API"]
