# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import cipd_ensure as cipd_ensure_module, sso as sso_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    step as step_module,
    time as time_module,
    url as url_module,
)

from .api import GerritApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    cipd_ensure: cipd_ensure_module.API
    json: json_module.API
    sso: sso_module.API
    step: step_module.API
    time: time_module.API
    url: url_module.API


__all__ = ["API", "DEPS"]
