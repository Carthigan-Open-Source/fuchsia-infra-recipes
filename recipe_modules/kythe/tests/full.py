# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    kythe as kythe_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    file as file_module,
    path as path_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    kythe: kythe_module.API
    path: path_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    file: file_module.TEST_API
    kythe: kythe_module.TEST_API


def RunSteps(api: DEPS) -> None:
    # api.kythe.kythe_dir needs to be both set and not set for coverage to be
    # complete, and this was easy.
    if api.buildbucket_util.is_tryjob:
        api.kythe.kythe_dir = api.path.start_dir / "kythe"
        api.kythe.kythe_libs_dir = api.path.start_dir / "kythe-libs"

    api.kythe.extract_and_upload(
        checkout_dir=api.path.start_dir / "checkout",
        build_dir=api.path.start_dir / "build",
        corpus="corpus",
        gcs_bucket="bucket",
        gcs_filename="filename",
        vnames_path="path/to/vnames.json",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("try") + api.buildbucket.try_build() + api.kythe.valid()

    yield (
        api.test("kzips")
        + api.step_data("glob kzips", api.file.glob_paths(["foo.kzip", "bar.kzip"]))
        + api.kythe.valid()
    )

    yield api.test("validation_no_output", status="FAILURE")

    yield api.test("validation_failure", status="FAILURE") + api.kythe.invalid()
