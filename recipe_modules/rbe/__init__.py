# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from PB.recipe_modules.fuchsia.rbe.properties import InputProperties

from RECIPE_MODULES.fuchsia import (
    bqupload as bqupload_module,
    cas_util as cas_util_module,
    cipd_ensure as cipd_ensure_module,
    gce_disk_manager as gce_disk_manager_module,
    utils as utils_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cas as cas_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    proto as proto_module,
    runtime as runtime_module,
    step as step_module,
    time as time_module,
)

from .api import RbeApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bqupload: bqupload_module.API
    buildbucket: buildbucket_module.API
    cas: cas_module.API
    cas_util: cas_util_module.API
    cipd_ensure: cipd_ensure_module.API
    context: context_module.API
    file: file_module.API
    gce_disk_manager: gce_disk_manager_module.API
    json: json_module.API
    path: path_module.API
    platform: platform_module.API
    properties: properties_module.API
    proto: proto_module.API
    runtime: runtime_module.API
    step: step_module.API
    time: time_module.API
    utils: utils_module.API


PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES"]
