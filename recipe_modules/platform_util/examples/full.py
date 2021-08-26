# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/platform_util",
    "fuchsia/status_check",
    "recipe_engine/platform",
    "recipe_engine/step",
]


def RunSteps(api):
    platform = api.platform_util.platform("fuchsia-arm64")
    assert not platform.is_win
    assert not platform.is_linux
    assert not platform.is_mac
    assert api.platform_util.host.is_host
    assert platform != api.platform_util.host
    assert platform != "foo"
    assert platform != 1
    step_result = api.step("platform things", cmd=None)
    step_result.presentation.logs["name"] = [platform.os]
    step_result.presentation.logs["arch"] = [platform.arch]
    step_result.presentation.logs["platform"] = [platform.platform]
    step_result.presentation.logs["triple"] = [platform.triple]
    step_result.presentation.logs["string"] = [str(platform)]


def GenTests(api):
    for platform in ("linux", "mac", "win"):
        yield api.status_check.test(platform) + api.platform.name(platform)
