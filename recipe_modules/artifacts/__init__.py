# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    cipd_ensure as cipd_ensure_module,
    gsutil as gsutil_module,
)
from RECIPE_MODULES.recipe_engine import (
    bcid_reporter as bcid_reporter_module,
    step as step_module,
)

from .api import ArtifactsApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bcid_reporter: bcid_reporter_module.API
    cipd_ensure: cipd_ensure_module.API
    gsutil: gsutil_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
