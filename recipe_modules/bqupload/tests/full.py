# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import bqupload as bqupload_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bqupload: bqupload_module.API


def RunSteps(api: DEPS) -> None:
    rows = [
        {
            "Name": "Name",
            "Value": 1,
        },
        {
            "Name": "Other Name",
            "Value": 2,
        },
    ]

    api.bqupload.insert(
        step_name="bqupload insert",
        project="gcloud_project",
        dataset="dataset",
        table="table",
        rows=rows,
        alert_emails=["foo@example.com", "bar@example.com"],
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
