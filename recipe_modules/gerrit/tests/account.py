# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import gerrit as gerrit_module
from RECIPE_MODULES.recipe_engine import buildbucket as buildbucket_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit: gerrit_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API


def RunSteps(api: DEPS) -> None:
    api.gerrit.account_query(
        "query accounts", "email:nobody@google.com", query_params=["DETAILS"]
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.buildbucket.try_build(
            project="manifest",
            git_repo="https://fuchsia.googlesource.com/manifest",
        )
        + api.post_check(post_process.MustRun, "query accounts")
        + api.post_process(post_process.DropExpectation)
    )
