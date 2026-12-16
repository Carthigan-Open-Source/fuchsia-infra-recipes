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
    git_checkout as git_checkout_module,
    gitiles as gitiles_module,
    jiri as jiri_module,
    jiri_pin as jiri_pin_module,
    roller_graph as roller_graph_module,
    sso as sso_module,
    utils as utils_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    change_verifier as change_verifier_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    random as random_module,
    raw_io as raw_io_module,
    step as step_module,
    time as time_module,
    url as url_module,
)

from .api import GerritDependencySatisfyApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    change_verifier: change_verifier_module.API
    context: context_module.API
    file: file_module.API
    gerrit: gerrit_module.API
    gerrit_auto_submit: gerrit_auto_submit_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    gitiles: gitiles_module.API
    jiri: jiri_module.API
    jiri_pin: jiri_pin_module.API
    json: json_module.API
    path: path_module.API
    random: random_module.API
    raw_io: raw_io_module.API
    roller_graph: roller_graph_module.API
    sso: sso_module.API
    step: step_module.API
    time: time_module.API
    url: url_module.API
    utils: utils_module.API


__all__ = ["API", "DEPS"]
