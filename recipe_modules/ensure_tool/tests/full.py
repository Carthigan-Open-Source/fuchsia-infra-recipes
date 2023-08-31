# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/ensure_tool",
    "recipe_engine/path",
]


def RunSteps(api):
    tool_manifest_path = api.path["start_dir"].join("tool_manifest.json")
    api.ensure_tool("tool", tool_manifest_path)
    tool_metadata = api.ensure_tool.get_tool_metadata("tool", tool_manifest_path)
    tool_metadata.version = "version:10"
    api.ensure_tool.write_tool_metadata(tool_manifest_path, tool_metadata)

    roller_metadata_path = api.path["start_dir"].join("roller_metadata.json")
    api.ensure_tool.get_roller_metadata(roller_metadata_path)


def GenTests(api):
    yield api.test("basic")
