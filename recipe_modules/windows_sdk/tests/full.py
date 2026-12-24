# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import windows_sdk as windows_sdk_module
from RECIPE_MODULES.recipe_engine import (
    platform as platform_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    platform: platform_module.API
    step: step_module.API
    windows_sdk: windows_sdk_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS) -> None:
    with api.windows_sdk():
        if api.platform.is_win:
            assert api.windows_sdk.sdk_dir
        api.step("gn", ["gn", "gen", "out/Release"])
        api.step("ninja", ["ninja", "-C", "out/Release"])


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    for plat in ("linux", "mac", "win"):
        yield api.test(plat) + api.platform.name(plat)

    yield (
        api.test("preinstalled_sdk")
        + api.platform.name("win")
        + api.properties(
            **{
                "$fuchsia/windows_sdk": {
                    "sdk_dir": "[CACHE]\\preinstalled_windows_sdk",
                }
            }
        )
        + api.post_check(post_process.DoesNotRun, "ensure_installed")
        + api.post_check(
            post_process.StepCommandContains,
            "read SetEnv.x64.json",
            [
                "[CACHE]\\preinstalled_windows_sdk\\Windows Kits\\10\\bin\\SetEnv.x64.json"
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )
