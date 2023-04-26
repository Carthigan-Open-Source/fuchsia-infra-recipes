# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/platform_util",
    "fuchsia/zlib",
]


def RunSteps(api):
    api.zlib.build(
        cmake_extra_args=["-CMAKE_ARG=foo"],
        platform=api.platform_util.host,
    )


def GenTests(api):
    yield api.test("basic")
