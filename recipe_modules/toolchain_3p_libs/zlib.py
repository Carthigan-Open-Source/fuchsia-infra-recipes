# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from .common import ExternalProject
from functools import cached_property

REPOSITORY = "https://fuchsia.googlesource.com/third_party/zlib"
REVISION = "refs/tags/v1.3.1"


class Zlib(ExternalProject):
    @cached_property
    def src_dir(self):
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple, cmake_extra_args=()):
        with self._api.step.nest("zlib"):
            options = super()._common_cmake_args()
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_SHARED_LINKER_FLAGS=-Wl,--undefined-version",
                ]
            )
            return super()._build(
                "zlib", self.src_dir, target_triple, options, use_dest_dir=True
            )
