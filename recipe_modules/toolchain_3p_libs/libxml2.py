# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/libxml2"
REVISION = "refs/tags/v2.9.12"


class Libxml2(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple: str, cmake_extra_args: Sequence[str] = ()) -> Path:
        with self._api.step.nest("libxml2"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                    "-DBUILD_SHARED_LIBS=OFF",
                    "-DLIBXML2_WITH_ICONV=OFF",
                    "-DLIBXML2_WITH_ICU=OFF",
                    "-DLIBXML2_WITH_LZMA=OFF",
                    "-DLIBXML2_WITH_PYTHON=OFF",
                    "-DLIBXML2_WITH_TESTS=OFF",
                    "-DLIBXML2_WITH_ZLIB=OFF",
                ]
            )
            return super()._build(
                "libxml2", self.src_dir, target_triple, options, use_dest_dir=False
            )
