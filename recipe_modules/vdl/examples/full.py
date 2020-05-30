# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/vdl",
]


def RunSteps(api):
    assert api.vdl.vdl_path


def GenTests(api):
    yield api.test("ensure_vdl")
