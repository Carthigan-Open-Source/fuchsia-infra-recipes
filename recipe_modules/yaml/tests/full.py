# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import yaml as yaml_module
from RECIPE_MODULES.recipe_engine import path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    path: path_module.API
    yaml: yaml_module.API


def RunSteps(api: DEPS) -> None:
    api.yaml.read_file(
        "read test.yaml", api.path.cleanup_dir / "test.yaml", test_data={}
    )
    api.yaml.write_file(
        "write test.yaml",
        api.path.cleanup_dir / "test.yaml",
        {"testdata": ["value1", "value2"]},
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
