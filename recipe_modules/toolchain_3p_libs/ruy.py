# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/github.com/google/ruy"
REVISION = "c08ec529fc91722bde519628d9449258082eb847"


class Ruy(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(
        self,
        target_triple: str,
        cmake_extra_args: Sequence[str] = (),
        cpuinfo_install_dir: Path | None = None,
    ) -> Path:
        with self._api.step.nest("ruy"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DRUY_MINIMAL_BUILD:BOOL=ON",
                    "-DRUY_ENABLE_INSTALL:BOOL=ON",
                ]
            )
            if cpuinfo_install_dir:
                options.extend(
                    [
                        "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
                        "-DRUY_FIND_CPUINFO:BOOL=ON",
                        f"-Dcpuinfo_DIR:PATH={cpuinfo_install_dir / 'share' / 'cpuinfo'}",
                    ]
                )
            return super()._build(
                "ruy", self.src_dir, target_triple, options, use_dest_dir=False
            )
