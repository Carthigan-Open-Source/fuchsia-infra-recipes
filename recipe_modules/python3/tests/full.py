# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/python3",
    "fuchsia/status_check",
    "recipe_engine/path",
    "recipe_engine/platform",
]


def RunSteps(api):
    api.python3("run script.py", [api.path["start_dir"].join("script.py")])


def GenTests(api):
    yield api.status_check.test("basic")
    yield api.status_check.test("windows") + api.platform.name("win")
