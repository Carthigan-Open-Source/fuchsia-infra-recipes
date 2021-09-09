# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


class EnsureToolApi(recipe_api.RecipeApi):
    """APIs for ensuring prebuilt tools are fetched."""

    def __init__(self, *args, **kwargs):
        super(EnsureToolApi, self).__init__(*args, **kwargs)

    def __call__(self, tool_name, manifest, executable_path=None):
        with self.m.step.nest("ensure %s" % tool_name):
            data = self.m.file.read_json(
                "read manifest",
                manifest,
                test_data={
                    "path": "path/to/%s" % tool_name,
                    "version": "version:pinned-version",
                },
            )
            return self.m.cipd.ensure_tool(
                data["path"], data["version"], executable_path=executable_path
            )
