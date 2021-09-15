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
    tool_manifest_path = api.path["start_dir"].join("tool_manifest.json")
    api.ensure_tool("tool", tool_manifest_path)
    tool_metadata = api.ensure_tool.get_tool_metadata("tool", tool_manifest_path)
    api.ensure_tool.write_tool_metadata(
        tool_manifest_path, tool_metadata.path, "new-version", do_not_autoroll=True
    )


def GenTests(api):
    yield api.status_check.test("basic")
