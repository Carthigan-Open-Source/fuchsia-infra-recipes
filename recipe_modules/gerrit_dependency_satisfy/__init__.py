# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia import (
    gerrit as gerrit_module,
    gerrit_auto_submit as gerrit_auto_submit_module,
    git as git_module,
    sso as sso_module,
    tree_status as tree_status_module,
    utils as utils_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    change_verifier as change_verifier_module,
    json as json_module,
    luci_config as luci_config_module,
    random as random_module,
    step as step_module,
    time as time_module,
    url as url_module,
)

from .api import GerritDependencySatisfyApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    change_verifier: change_verifier_module.API
    gerrit: gerrit_module.API
    gerrit_auto_submit: gerrit_auto_submit_module.API
    git: git_module.API
    json: json_module.API
    luci_config: luci_config_module.API
    random: random_module.API
    sso: sso_module.API
    step: step_module.API
    time: time_module.API
    tree_status: tree_status_module.API
    url: url_module.API
    utils: utils_module.API


__all__ = ["API", "DEPS"]
