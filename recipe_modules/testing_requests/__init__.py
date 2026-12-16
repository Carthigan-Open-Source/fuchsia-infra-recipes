# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    artifacts as artifacts_module,
    cas_util as cas_util_module,
    cipd_ensure as cipd_ensure_module,
    emu as emu_module,
    gce as gce_module,
    nsjail as nsjail_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    file as file_module,
    futures as futures_module,
    json as json_module,
    path as path_module,
    step as step_module,
    swarming as swarming_module,
)

from .api import TestingRequestsApi as API
from .test_api import FuchsiaTestingRequestsTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifacts: artifacts_module.API
    buildbucket: buildbucket_module.API
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cipd_ensure: cipd_ensure_module.API
    emu: emu_module.API
    file: file_module.API
    futures: futures_module.API
    gce: gce_module.API
    json: json_module.API
    nsjail: nsjail_module.API
    path: path_module.API
    step: step_module.API
    swarming: swarming_module.API


__all__ = ["API", "DEPS", "TEST_API"]
