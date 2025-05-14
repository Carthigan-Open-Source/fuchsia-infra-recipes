# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/platform_util",
    "fuchsia/zlib",
    "recipe_engine/path",
]


def RunSteps(api):
    api.zlib.build(
        cmake_extra_args=["-CMAKE_ARG=foo"],
        platform=api.platform_util.host,
        install_dir=api.path.start_dir / "install",
    )


def GenTests(api):
    yield api.test("basic")
