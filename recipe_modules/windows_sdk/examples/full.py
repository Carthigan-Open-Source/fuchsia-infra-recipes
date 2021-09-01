# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/status_check",
    "fuchsia/windows_sdk",
    "recipe_engine/platform",
    "recipe_engine/step",
]


def RunSteps(api):
    with api.windows_sdk():
        if api.platform.is_win:
            assert api.windows_sdk.sdk_dir
        api.step("gn", ["gn", "gen", "out/Release"])
        api.step("ninja", ["ninja", "-C", "out/Release"])


def GenTests(api):
    for platform in ("linux", "mac", "win"):
        yield api.status_check.test(platform) + api.platform.name(platform)
