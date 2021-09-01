# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/cipd_platform",
    "fuchsia/status_check",
    "recipe_engine/platform",
]


def RunSteps(api):
    assert api.cipd_platform.name == "linux-amd64"


def GenTests(api):
    yield (
        api.status_check.test("basic")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
    )
