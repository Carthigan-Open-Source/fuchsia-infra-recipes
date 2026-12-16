# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://chromium.googlesource.com/external/gitlab.com/libeigen/eigen/"
REVISION = "33d0937c6bdf5ec999939fb17f2a553183d14a74"


class Eigen(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple: str, cmake_extra_args: Sequence[str] = ()) -> Path:
        with self._api.step.nest("eigen"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DEIGEN_BUILD_DOC:BOOL=OFF",
                    "-DEIGEN_BUILD_TESTING:BOOL=OFF",
                ]
            )
            return super()._build(
                "eigen", self.src_dir, target_triple, options, use_dest_dir=False
            )
