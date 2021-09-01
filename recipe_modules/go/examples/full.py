# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/go",
    "fuchsia/status_check",
    "recipe_engine/platform",
]


def RunSteps(api):
    assert api.go.go_root
    api.go("build", "fuchsia.googlesource.com/foo")


def GenTests(api):
    yield (api.status_check.test("basic") + api.platform("linux", 64))
