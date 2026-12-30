# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
)
from RECIPE_MODULES.recipe_engine import file as file_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    checkout: checkout_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API


def RunSteps(api: DEPS) -> None:
    api.checkout.fuchsia_with_options(
        manifest="minimal",
        remote="https://fuchsia.googlesource.com/integration",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test(
            "non_dict_package_overrides", tryjob=True, status="FAILURE"
        )
        + api.step_data(
            "checkout.read package overrides",
            api.file.read_json([]),
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"package_overrides\.json must contain a JSON object",
        )
        + api.post_process(post_process.DropExpectation)
    )
