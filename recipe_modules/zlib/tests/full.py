# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/platform_util",
    "fuchsia/status_check",
    "fuchsia/zlib",
]


def RunSteps(api):
    api.zlib.build(
        args=["-CMAKE_ARG=foo"],
        platform=api.platform_util.host,
    )


def GenTests(api):
    yield api.status_check.test("basic")
