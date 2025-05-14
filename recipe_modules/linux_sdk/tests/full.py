# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/linux_sdk",
    "recipe_engine/platform",
]


def RunSteps(api):
    with api.linux_sdk():
        if api.platform.is_linux:
            assert api.linux_sdk.sysroot


def GenTests(api):
    for platform in ("linux", "mac", "win"):
        yield api.test(platform) + api.platform.name(platform)
