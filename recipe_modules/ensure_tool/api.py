# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from collections import namedtuple

from recipe_engine import recipe_api


ToolMetadata = namedtuple("ToolMetadata", ["path", "version", "do_not_autoroll"])


class EnsureToolApi(recipe_api.RecipeApi):
    """APIs for ensuring prebuilt tools are fetched."""

    def __init__(self, *args, **kwargs):
        super(EnsureToolApi, self).__init__(*args, **kwargs)

    def get_tool_metadata(self, tool_name, manifest_path):
        """
        Read a tool manifest and return its path and version.

        Args:
            tool_name (str): Name of tool to pass to test data.
            manifest (Path): Path to tool manifest JSON which has keys "path"
              and "version".

        Returns:
            ToolMetadata: Tool metadata from manifest.
        """
        metadata = self.m.file.read_json(
            "read manifest",
            manifest_path,
            test_data={
                "path": "path/to/%s" % tool_name,
                "version": "version:pinned-version",
            },
        )
        return ToolMetadata(
            metadata["path"],
            metadata["version"],
            metadata.get("do_not_autoroll", False),
        )

    def write_tool_metadata(self, manifest_path, path, version, do_not_autoroll=False):
        """
        Write a tool metadata to a manifest.

        Args:
            manifest_path (Path): Path to tool manifest JSON to write.
            path (str): Tool CIPD path.
            version (str): Tool CIPD version.
            do_not_autoroll (bool): Whether to instruct autorollers to ignore
              the tool.
        """
        data = {
            "path": path,
            "version": version,
        }
        # Don't write this entry by default.
        if do_not_autoroll:
            data["do_not_autoroll"] = True
        self.m.file.write_json(
            "write manifest",
            manifest_path,
            data,
        )

    def __call__(self, tool_name, manifest_path, executable_path=None):
        """
        Given a tool manifest, ensure the tool and return its Path.

        Args:
            tool_name (str): Human-readable tool name to embed in step name.
              Also passed to get_tool_metadata().
            manifest_path (Path): Passed to get_tool_metadata().
            executable_path (Path): Passed to api.cipd.ensure_tool().

        Returns:
            Path: Path to tool.
        """
        with self.m.step.nest("ensure %s" % tool_name):
            tool_metadata = self.get_tool_metadata(tool_name, manifest_path)
            return self.m.cipd.ensure_tool(
                tool_metadata.path,
                tool_metadata.version,
                executable_path=executable_path,
            )
