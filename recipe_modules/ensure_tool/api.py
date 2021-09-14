# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


class EnsureToolApi(recipe_api.RecipeApi):
    """APIs for ensuring prebuilt tools are fetched."""

    def __init__(self, *args, **kwargs):
        super(EnsureToolApi, self).__init__(*args, **kwargs)

    def get_tool_metadata(self, tool_name, manifest):
        """
        Read a tool manifest and return its path and version.

        Args:
            tool_name (str): Name of tool to pass to test data.
            manifest (Path): Path to tool manifest JSON which has keys "path"
              and "version".

        Returns:
            (str, str): Tool (path, version) tuple.
        """
        metadata = self.m.file.read_json(
            "read manifest",
            manifest,
            test_data={
                "path": "path/to/%s" % tool_name,
                "version": "version:pinned-version",
            },
        )
        return metadata["path"], metadata["version"]

    def write_tool_metadata(self, manifest, path, version):
        """
        Write a tool metadata to a manifest.

        Args:
            manifest (Path): Path to tool manifest JSON to write.
            path (str): Tool path in CIPD.
            version (str): Tool version in CIPD.
        """
        self.m.file.write_json(
            "write manifest",
            manifest,
            {
                "path": path,
                "version": version,
            },
        )

    def __call__(self, tool_name, manifest, executable_path=None):
        """
        Given a tool manifest, ensure the tool and return its Path.

        Args:
            tool_name (str): Human-readable tool name to embed in step name.
              Also passed to get_tool_metadata().
            manifest (Path): Passed to get_tool_metadata().
            executable_path (Path): Passed to api.cipd.ensure_tool().

        Returns:
            Path: Path to tool.
        """
        with self.m.step.nest("ensure %s" % tool_name):
            path, version = self.get_tool_metadata(tool_name, manifest)
            return self.m.cipd.ensure_tool(
                path, version, executable_path=executable_path
            )
