# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import docker as docker_module, gsutil as gsutil_module
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    step as step_module,
)

from .api import KytheApi as API
from .test_api import KytheTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd: cipd_module.API
    context: context_module.API
    docker: docker_module.API
    file: file_module.API
    gsutil: gsutil_module.API
    json: json_module.API
    path: path_module.API
    step: step_module.API


__all__ = ["API", "DEPS", "TEST_API"]
