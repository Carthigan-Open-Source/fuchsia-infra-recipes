# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import cipd_resolver as cipd_resolver_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd_resolver: cipd_resolver_module.API


def RunSteps(api: DEPS) -> None:
    api.cipd_resolver.resolve_common_tags(
        ref="latest",
        tag_name="git_revision",
        packages=["foo", "bar"],
        packages_requiring_ref=["foo"],
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
