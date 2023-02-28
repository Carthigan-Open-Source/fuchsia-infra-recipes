# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/status_check",
    "fuchsia/zlib",
    "recipe_engine/path",
]


def RunSteps(api):
    cmake_path = api.path["start_dir"].join("zlib")
    api.zlib.build(cmake_path, ["-CMAKE_ARG=foo"])


def GenTests(api):
    yield api.status_check.test("basic")
