# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import platform_util as platform_util_module
from RECIPE_MODULES.recipe_engine import (
    platform as platform_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    platform_util: platform_util_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    platform: platform_module.TEST_API


def RunSteps(api: DEPS) -> None:
    platform = api.platform_util.platform("fuchsia-arm64")
    assert platform.is_fuchsia
    assert platform.normalized_platform_name == "fuchsia"
    assert not platform.is_win
    assert not platform.is_linux
    assert not platform.is_mac
    assert api.platform_util.host.is_host
    assert platform != api.platform_util.host
    assert platform != "foo"
    assert platform != 1
    step_result = api.step.empty("platform things")
    step_result.presentation.logs["name"] = [platform.os]
    step_result.presentation.logs["arch"] = [platform.arch]
    step_result.presentation.logs["platform"] = [platform.platform]
    step_result.presentation.logs["triple"] = [platform.triple]
    step_result.presentation.logs["string"] = [str(platform)]
    platform = api.platform_util.platform_from_triple("x86_64-unknown-linux-gnu")
    assert platform.is_linux
    assert platform.normalized_platform_name == "linux"
    assert not platform.is_win
    assert not platform.is_fuchsia
    assert not platform.is_mac
    step_result = api.step.empty("platform things")
    step_result.presentation.logs["name"] = [platform.os]
    step_result.presentation.logs["arch"] = [platform.arch]
    step_result.presentation.logs["platform"] = [platform.platform]
    step_result.presentation.logs["triple"] = [platform.triple]
    step_result.presentation.logs["string"] = [str(platform)]


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    for plat in ("linux", "mac", "win"):
        yield api.test(plat) + api.platform.name(plat)
