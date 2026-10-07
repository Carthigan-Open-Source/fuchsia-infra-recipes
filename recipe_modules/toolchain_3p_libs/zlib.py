# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/zlib"
REVISION = "5a82f71ed1dfc0bec044d9702463dbdf84ea3b71"


class Zlib(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple: str, cmake_extra_args: Sequence[str] = ()) -> Path:
        platform = self._api.platform_util.platform_from_triple(target_triple)
        with self._api.step.nest("zlib"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                    "-DZLIB_BUILD_SHARED=OFF",
                    # Prevent building zlib test on Windows.
                    # The test coverage feature causing missing symbols issues.
                    "-DZLIB_BUILD_TESTING=OFF",
                ]
            )
            if platform.is_linux or platform.is_fuchsia:
                options.extend(
                    [
                        "-DCMAKE_SHARED_LINKER_FLAGS=-Wl,--undefined-version",
                    ]
                )
            return super()._build(
                "zlib", self.src_dir, target_triple, options, use_dest_dir=True
            )
