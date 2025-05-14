# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/zstd",
    "recipe_engine/path",
]


def RunSteps(api):
    api.zstd.build(
        cmake_extra_args=["-CMAKE_ARG=foo"],
        install_dir=api.path.start_dir / "install",
    )


def GenTests(api):
    yield api.test("basic")
