# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    builder_state as builder_state_module,
    gerrit as gerrit_module,
    git as git_module,
    tree_status as tree_status_module,
    utils as utils_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    change_verifier as change_verifier_module,
    cv as cv_module,
    futures as futures_module,
    json as json_module,
    luci_config as luci_config_module,
    properties as properties_module,
    proto as proto_module,
    random as random_module,
    step as step_module,
    time as time_module,
    url as url_module,
)

from .api import GerritAutoSubmitApi as API
from .test_api import GerritAutoSubmitTestApi as TEST_API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    builder_state: builder_state_module.API
    change_verifier: change_verifier_module.API
    cv: cv_module.API
    futures: futures_module.API
    gerrit: gerrit_module.API
    git: git_module.API
    json: json_module.API
    luci_config: luci_config_module.API
    properties: properties_module.API
    proto: proto_module.API
    random: random_module.API
    step: step_module.API
    time: time_module.API
    tree_status: tree_status_module.API
    url: url_module.API
    utils: utils_module.API


__all__ = ["API", "DEPS", "TEST_API"]
