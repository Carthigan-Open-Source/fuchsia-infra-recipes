# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import bigquery as bigquery_module
from RECIPE_MODULES.recipe_engine import path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bigquery: bigquery_module.API
    path: path_module.API


def RunSteps(api: DEPS) -> None:
    api.bigquery.project = "cloud-project"
    api.bigquery.query(
        "run query",
        "SELECT id FROM table",
        api.path.start_dir / "out.json",
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
