# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    roller_configurator as roller_configurator_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    roller_configurator: roller_configurator_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API


def RunSteps(api: DEPS):
    api.roller_configurator.validate()
    api.roller_configurator.resolve(".")

    api.roller_configurator.validate("/fuchsia")
    api.roller_configurator.resolve(".", "/fuchsia")


def GenTests(api: TEST_DEPS):
    yield api.buildbucket_util.test(
        "basic", project="fuchsia", git_repo="https://fuchsia.googlesource.com/fuchsia"
    )

    yield api.buildbucket_util.test(
        "error",
        project="fuchsia",
        git_repo="https://fuchsia.googlesource.com/fuchsia",
        status="FAILURE",
    ) + api.step_data("validate", retcode=1)
