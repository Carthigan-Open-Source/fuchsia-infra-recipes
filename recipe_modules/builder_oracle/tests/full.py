# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/builder_oracle",
    "fuchsia/status_check",
]


def RunSteps(api):
    api.builder_oracle.simulate([("a", "b"), ("c", "d")])


def GenTests(api):
    yield api.status_check.test("basic")
