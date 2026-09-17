# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from PB.recipe_modules.fuchsia.macos_sdk.properties import InputProperties

from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    raw_io as raw_io_module,
    runtime as runtime_module,
    step as step_module,
    time as time_module,
    version as version_module,
)

from .api import MacOSSDKApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd: cipd_module.API
    context: context_module.API
    file: file_module.API
    path: path_module.API
    platform: platform_module.API
    raw_io: raw_io_module.API
    runtime: runtime_module.API
    step: step_module.API
    time: time_module.API
    version: version_module.API


PROPERTIES = InputProperties

__all__ = ["API", "DEPS", "PROPERTIES"]
