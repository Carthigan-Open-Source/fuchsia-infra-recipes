# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cipd_ensure as cipd_ensure_module,
    reported_step as reported_step_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    file as file_module,
    json as json_module,
    path as path_module,
    raw_io as raw_io_module,
    service_account as service_account_module,
    step as step_module,
)

from .api import BinarySizeApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    cipd_ensure: cipd_ensure_module.API
    file: file_module.API
    json: json_module.API
    path: path_module.API
    raw_io: raw_io_module.API
    reported_step: reported_step_module.API
    service_account: service_account_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
