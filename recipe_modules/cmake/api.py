# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import config_types
from recipe_engine import recipe_api


class CMakeApi(recipe_api.RecipeApi):
    """APIs for interacting with CMake."""

    def __call__(
        self,
        src_dir,
        build_dir,
        build_type=None,
        generator="Ninja",
        cache=None,
        cache_entries=(),
        extra_args=(),
        step_name="cmake",
    ):
        base_cmd = [
            self.path.join("bin", "cmake"),
            "-S",
            src_dir,
            "-B",
            build_dir,
        ]

        args = []
        if generator:
            args.extend(["-G", generator])
        if cache:
            args.extend(["-C", cache])
        if build_type:
            args.extend([f"-DCMAKE_BUILD_TYPE={build_type}"])
        for entry in cache_entries:
            args.extend(["-D", entry])
        args.extend(extra_args)
        return self.m.step(
            step_name,
            base_cmd + [self._normalize(arg) for arg in args],
        )

    @property
    def path(self):
        return self.m.ensure_tool(
            "cmake",
            self.resource("tool_manifest.json"),
            executable_path="",
        )

    def _normalize(self, path):
        # CMake only accept '/' as path delimiter, even on Windows.
        # This helper function replaces '\' with '/' on Windows platform.
        # Do not normalize recipe engine Path objects as they are already
        # normalized on Windows.
        return (
            path.replace("\\", "/")
            if self.m.platform.is_win and not isinstance(path, config_types.Path)
            else path
        )
