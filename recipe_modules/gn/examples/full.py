# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/gn",
    "fuchsia/status_check",
]


def RunSteps(api):
    api.gn("gen", "//a", "//b", "//c")


def GenTests(api):
    yield api.status_check.test("basic")
