# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/zstd"
REVISION = "f8745da6ff1ad1e7bab384bd1f9d742439278e99"


class Zstd(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple: str, cmake_extra_args: Sequence[str] = ()) -> Path:
        with self._api.step.nest("zstd"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                    "-DZSTD_BUILD_SHARED=OFF",
                ]
            )
            return super()._build(
                "zstd",
                self.src_dir / "build" / "cmake",
                target_triple,
                options,
                use_dest_dir=True,
            )
