# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import macos_sdk as macos_sdk_module
from RECIPE_MODULES.recipe_engine import (
    platform as platform_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    macos_sdk: macos_sdk_module.API
    platform: platform_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    platform: platform_module.TEST_API
    raw_io: raw_io_module.TEST_API


def RunSteps(api: DEPS) -> None:
    with api.macos_sdk(additional_sdks=[("sdk_version", "xcode_version")]):
        if api.platform.is_mac:
            assert api.macos_sdk.sdk_dir
            assert api.macos_sdk.sysroot
        api.step("gn", ["gn", "gen", "out/Release"])
        api.step("ninja", ["ninja", "-C", "out/Release"])


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    for plat in ("linux", "mac", "win"):
        yield api.test(plat) + api.platform.name(plat)

    yield (
        api.test("mac_9", status="INFRA_FAILURE")
        + api.platform.name("mac")
        + api.step_data(
            "find macOS version",
            stdout=api.raw_io.output_text("9.0.0"),
        )
    )
