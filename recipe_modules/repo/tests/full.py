# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    repo as repo_module,
)
from RECIPE_MODULES.recipe_engine import path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    path: path_module.API
    repo: repo_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    repo: repo_module.TEST_API


def RunSteps(api: DEPS) -> None:
    api.repo.checkout_from_build_input(
        remote="https://fuchsia.googlesource.com/manifest",
        path=api.path.start_dir,
    )
    api.repo.snapshot(
        step_name="get snapshot",
        path=api.path.start_dir,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    snapshot_data = api.repo.snapshot(
        step_name="get snapshot",
        projects=["foo/bar", "bar/baz"],
    )
    yield api.buildbucket_util.test("cq", tryjob=True) + snapshot_data
    yield api.buildbucket_util.test("ci", tryjob=False, repo="manifest") + snapshot_data
