# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/status_check",
    "fuchsia/tensorflow",
]


def RunSteps(api):
    assert api.tensorflow.path
    assert api.tensorflow.aot_compiler
    assert api.tensorflow.vpython_spec


def GenTests(api):
    yield api.status_check.test("basic")
