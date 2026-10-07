# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import issuetracker as issuetracker_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    issuetracker: issuetracker_module.API


def RunSteps(api: DEPS) -> None:
    api.issuetracker.file_bug(
        "file bug",
        "Bug title",
        "A detailed description",
        12345,
    )
    api.issuetracker.mark_issue_as_fixed("make issue as fixed", "12345678")


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
