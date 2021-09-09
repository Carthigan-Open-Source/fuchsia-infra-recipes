# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/ensure_tool",
    "fuchsia/status_check",
    "recipe_engine/path",
]


def RunSteps(api):
    api.ensure_tool("ensure tool", api.path["start_dir"].join("tool_manifest.json"))


def GenTests(api):
    yield api.status_check.test("basic")
