# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import debug_symbols as debug_symbols_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    debug_symbols: debug_symbols_module.API


def RunSteps(api: DEPS) -> None:
    api.debug_symbols.fetch_and_upload(
        packages=["foo-debug-symbols-amd64", "foo-debug-symbols-arm64"],
        version="version:123",
        buckets=["foo", "bar"],
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
