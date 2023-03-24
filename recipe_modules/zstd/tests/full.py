# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/zstd",
]


def RunSteps(api):
    api.zstd.build(["-CMAKE_ARG=foo"])


def GenTests(api):
    yield api.test("basic")
