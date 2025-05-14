# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/tensorflow",
]


def RunSteps(api):
    assert api.tensorflow.path
    assert api.tensorflow.aot_compiler
    assert api.tensorflow.vpython_spec


def GenTests(api):
    yield api.test("basic")
