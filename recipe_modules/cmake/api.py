# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS


class CMakeApi(recipe_api.RecipeApi):
    """APIs for interacting with CMake."""

    m: DEPS

    def build_with_ninja(
        self,
        src_dir: config_types.Path,
        build_type: str | None = None,
        cache: config_types.Path | str | None = None,
        cache_entries: Iterable[str] = (),
        extra_args: Iterable[str | config_types.Path] = (),
        build_args: Iterable[str] = (),
        install_cmd: str = "install",
        ninja_jobs: int | None = None,
        build_dir: config_types.Path | None = None,
        install_dir: config_types.Path | None = None,
    ) -> config_types.Path | None:
        """
        Build with CMake and Ninja.

        Args:
            build_args (seq(str)): Passed to ninja build.
            install_args (seq(str)): Passed to ninja install.
            ninja_jobs (int): Ninja jobs. Defaults to `api.platform.cpu_count`.
            extra_args (seq(str)): Args to pass to cmake.
            build_dir (Path): Path to build dir. If not specified, use a
              temporary directory.
            install_dir (Path): Path to install dir.

        Returns:
            Path: Path to install dir.
        """
        build_dir = build_dir or self.m.path.mkdtemp(prefix="build")
        self(
            step_name="configure",
            src_dir=src_dir,
            build_dir=build_dir,
            build_type=build_type,
            cache=cache,
            cache_entries=cache_entries,
            extra_args=extra_args,
        )
        self.m.ninja(
            "build",
            ninja_args=build_args,
            build_dir=build_dir,
            ninja_jobs=ninja_jobs or self.m.platform.cpu_count,
        )
        with self.m.context(env={"DESTDIR": str(install_dir)} if install_dir else None):
            self.m.ninja(
                "install",
                [install_cmd],
                build_dir=build_dir,
            )
        return install_dir

    # TODO(fxbug.dev/122100): Consider replacing all direct cmake invocations
    # with self.build_with_ninja(), then remove this function.
    def __call__(
        self,
        src_dir: config_types.Path,
        build_dir: config_types.Path,
        build_type: str | None = None,
        generator: str | None = "Ninja",
        cache: config_types.Path | str | None = None,
        cache_entries: Iterable[str] = (),
        extra_args: Iterable[str | config_types.Path] = (),
        step_name: str = "cmake",
    ) -> step_data.StepData:
        base_cmd = [
            self.path / "bin" / "cmake",
            "-S",
            src_dir,
            "-B",
            build_dir,
        ]

        args: list[str | config_types.Path] = []
        if generator:
            args.extend(["-G", generator])
        if cache:
            args.extend(["-C", cache])
        if build_type:
            args.extend([f"-DCMAKE_BUILD_TYPE={build_type}"])
        for entry in cache_entries:
            args.extend(["-D", entry])
        args.extend(extra_args)

        try:
            res = self.m.step(
                step_name,
                base_cmd + [self._normalize(arg) for arg in args],
            )
        finally:
            try:
                self.m.file.read_text(
                    "read CMakeConfigureLog.yaml",
                    build_dir.joinpath("CMakeFiles", "CMakeConfigureLog.yaml"),
                )
            except Exception:  # pragma: no cover
                pass
        return res

    @property
    def path(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/third_party/cmake/${platform}",
            executable_path="",
        )

    def _normalize(self, path: str | config_types.Path) -> str | config_types.Path:
        # CMake only accept '/' as path delimiter, even on Windows.
        # This helper function replaces '\' with '/' on Windows platform.
        # Do not normalize recipe engine Path objects as they are already
        # normalized on Windows.
        return (
            path.replace("\\", "/")
            if self.m.platform.is_win and not isinstance(path, config_types.Path)
            else path
        )
