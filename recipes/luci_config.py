# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for testing LUCI configs."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.luci_config import InputProperties

from RECIPE_MODULES.fuchsia import (
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
    sso as sso_module,
    validate_lucicfg as validate_lucicfg_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    git_checkout: git_checkout_module.API
    raw_result: raw_result_module.API
    sso: sso_module.API
    validate_lucicfg: validate_lucicfg_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    validate_lucicfg: validate_lucicfg_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout_root, _ = api.git_checkout(api.sso.sso_to_https(props.remote))
    api.validate_lucicfg(checkout_root, props.validate_lucicfg_options)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic") + api.properties(
        InputProperties(
            remote="https://fuchsia.googlesource.com/integration",
            validate_lucicfg_options=api.validate_lucicfg.options(),
        )
    )
