# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/protobuf"
REVISION = "refs/tags/v36.1"


class Protobuf(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(
        self,
        target_triple: str,
        cmake_extra_args: Sequence[str] = (),
        absl_install_dir: Path | None = None,
        zlib_install_dir: Path | None = None,
    ) -> Path:
        platform = self._api.platform_util.platform_from_triple(target_triple)
        with self._api.step.nest("protobuf"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-Dprotobuf_BUILD_TESTS:BOOL=OFF",
                    "-Dprotobuf_BUILD_SHARED_LIBS:BOOL=OFF",
                    "-Dprotobuf_INSTALL:BOOL=ON",
                    "-Dprotobuf_LOCAL_DEPENDENCIES_ONLY:BOOL=ON",
                ]
            )
            if absl_install_dir:
                options.append(
                    f"-Dabsl_DIR:PATH={absl_install_dir.joinpath('lib', 'cmake', 'absl')}"
                )
            if zlib_install_dir:
                options.extend(
                    [
                        "-Dprotobuf_WITH_ZLIB:BOOL=ON",
                        f"-DZLIB_INCLUDE_DIR={zlib_install_dir / 'include'}",
                        f"-DZLIB_LIBRARY={zlib_install_dir / 'lib' / ('zs.lib' if platform.is_win else 'libz.a')}",
                    ]
                )
            return super()._build(
                "protobuf",
                self.src_dir,
                target_triple,
                options,
                use_dest_dir=False,
            )
