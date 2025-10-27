# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from functools import cached_property

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/abseil-cpp"
REVISION = "ac267be5cf9b722a89c0293ccaa7df1ecdb3a446"


class Absl(ExternalProject):
    @cached_property
    def src_dir(self):
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple, cmake_extra_args=()):
        with self._api.step.nest("absl"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                    "-DABSL_BUILD_TESTING:BOOL=OFF",
                    "-DABSL_ENABLE_INSTALL:BOOL=ON",
                ]
            )
            return super()._build(
                "absl", self.src_dir, target_triple, options, use_dest_dir=False
            )
