# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and testing Cobalt."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.cobalt import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    checkout: checkout_module.API
    context: context_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    cobalt_project_name = props.jiri_project or "cobalt"

    # Start the cobalt build process.
    with api.context(cwd=checkout.project_path(cobalt_project_name)):
        api.step("setup", ["./cobaltb.py", "setup"])
        api.step("build", ["./cobaltb.py", "build"])
        api.step("lint", ["./cobaltb.py", "lint", "--all"])
        api.step("test", ["./cobaltb.py", "test"])


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties() -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                manifest="cobalt", remote="https://fuchsia.googlesource.com/manifest"
            )
        )

    yield api.buildbucket_util.test("ci") + properties()

    yield api.buildbucket_util.test("cq_try", tryjob=True) + properties()
