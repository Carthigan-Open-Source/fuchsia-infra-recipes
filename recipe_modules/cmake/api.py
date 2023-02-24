# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


class CMakeApi(recipe_api.RecipeApi):
    """APIs for interacting with CMake."""

    def __call__(
        self,
        src_dir,
        build_dir,
        generator="Ninja",
        cache=None,
        cache_entries=(),
        step_name="cmake",
    ):
        cmake_command = [
            self.path.join("bin", "cmake"),
            "-S",
            src_dir,
            "-B",
            build_dir,
        ]
        if generator:
            cmake_command.extend(["-G", generator])
        if cache:
            cmake_command.extend(["-C", cache])
        for entry in cache_entries:
            cmake_command.extend(["-D", entry])
        return self.m.step(step_name, [self._normalize(arg) for arg in cmake_command])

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
        return path.replace("\\", "/") if self.m.platform.is_win else path
