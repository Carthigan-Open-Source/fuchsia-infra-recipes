# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from functools import cached_property

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/zstd"
REVISION = "63779c798237346c2b245c546c40b72a5a5913fe"


class Zstd(ExternalProject):
    @cached_property
    def src_dir(self):
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple, cmake_extra_args=()):
        with self._api.step.nest("zstd"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DZSTD_BUILD_SHARED=OFF",
                    # TODO: once we no longer build libLTO, we can drop this
                    "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                ]
            )
            return super()._build(
                "zstd",
                self.src_dir / "build" / "cmake",
                target_triple,
                options,
                use_dest_dir=True,
            )
