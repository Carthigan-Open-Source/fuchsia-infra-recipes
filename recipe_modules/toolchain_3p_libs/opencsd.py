# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://llvm.googlesource.com/third_party/OpenCSD/"
REVISION = "refs/tags/v1.8.4"


class OpenCSD(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(
        self,
        target_triple: str,
        cmake_extra_args: Sequence[str] = (),
    ) -> Path:
        with self._api.step.nest("opencsd"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DOPENCSD_BUILD_MIN_LIB_STATIC=ON",
                ]
            )
            return super()._build(
                "opencsd", self.src_dir, target_triple, options, use_dest_dir=True
            )
