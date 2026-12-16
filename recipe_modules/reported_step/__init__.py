# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    proto as proto_module,
    raw_io as raw_io_module,
    resultdb as resultdb_module,
    runtime as runtime_module,
    step as step_module,
)

from .api import ReportedStepApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    proto: proto_module.API
    raw_io: raw_io_module.API
    resultdb: resultdb_module.API
    runtime: runtime_module.API
    step: step_module.API


__all__ = ["API", "DEPS"]
