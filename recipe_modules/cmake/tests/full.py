# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/cmake",
    "fuchsia/status_check",
    "recipe_engine/path",
]


def RunSteps(api):
    api.cmake(
        api.path["start_dir"].join("src"),
        api.path["start_dir"].join("build"),
        cache=api.path["start_dir"].join("src", "Cache.cmake"),
        cache_entries=["CMAKE_INSTALL_PREFIX=/usr"],
        build_type="Release",
    )


def GenTests(api):
    yield api.status_check.test("basic")
