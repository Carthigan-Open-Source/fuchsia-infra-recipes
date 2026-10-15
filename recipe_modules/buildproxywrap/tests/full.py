# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import buildproxywrap as buildproxywrap_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildproxywrap: buildproxywrap_module.API


def RunSteps(api: DEPS) -> None:
    bpw = api.buildproxywrap.new_instance()
    bpw.env()
    bpw.ro_mounts()
    bpw.rw_mounts()
    bpw.auth_proxied_cmd(["foo", "bar"])
    bpw.proxied_step(
        "proxied step",
        ["foo", "bar"],
        ok_ret="any",
        timeout=60,
    )


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("default")
