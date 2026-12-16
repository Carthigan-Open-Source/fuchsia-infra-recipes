# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/flatbuffers"
REVISION = "fb9afbafc7dfe226b9db54d4923bfb8839635274"


class Flatbuffers(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple: str, cmake_extra_args: Sequence[str] = ()) -> Path:
        with self._api.step.nest("flatbuffers"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DFLATBUFFERS_BUILD_TESTS:BOOL=OFF",
                ]
            )
            return super()._build(
                "flatbuffers", self.src_dir, target_triple, options, use_dest_dir=False
            )
