# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/status_check",
    "fuchsia/windows_sdk",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/step",
]


def RunSteps(api):
    with api.windows_sdk():
        sdk_dir = api.windows_sdk.sdk_dir if api.platform.is_win else None
        api.step("gn", ["gn", "gen", "out/Release"])
        api.step("ninja", ["ninja", "-C", "out/Release"])


def GenTests(api):
    for platform in ("linux", "mac", "win"):
        properties = {
            "buildername": "test_builder",
        }
        yield (
            api.status_check.test(platform)
            + api.platform.name(platform)
            + api.properties.generic(**properties)
        )
