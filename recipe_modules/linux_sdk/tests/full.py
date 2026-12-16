# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import linux_sdk as linux_sdk_module
from RECIPE_MODULES.recipe_engine import (
    platform as platform_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    linux_sdk: linux_sdk_module.API
    platform: platform_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS) -> None:
    with api.linux_sdk():
        if api.platform.is_linux:
            assert api.linux_sdk.sysroot


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    for plat in ("linux", "mac", "win"):
        yield api.test(plat) + api.platform.name(plat)

    yield (
        api.test("override_package_and_version")
        + api.platform.name("linux")
        + api.properties(
            **{
                "$fuchsia/linux_sdk": {
                    "cipd_package": "fuchsia/third_party/sysroot/bionic",
                    "cipd_version": "git_revision:abc",
                }
            }
        )
        + api.post_check(
            post_process.StepCommandContains,
            "install fuchsia/third_party/sysroot/bionic.ensure_installed",
            ["fuchsia/third_party/sysroot/bionic git_revision:abc"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("incomplete_override")
        + api.platform.name("linux")
        + api.properties(
            **{
                "$fuchsia/linux_sdk": {
                    "cipd_package": "fuchsia/third_party/sysroot/bionic",
                }
            }
        )
        + api.expect_exception("ValueError")
        + api.post_process(post_process.DropExpectation)
    )
