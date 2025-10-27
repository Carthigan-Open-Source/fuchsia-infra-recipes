# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from functools import cached_property

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/github.com/google/gemmlowp"
REVISION = "16e8662c34917be0065110bfcd9cc27d30f52fdf"


class Gemmlowp(ExternalProject):
    @cached_property
    def src_dir(self):
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple, cmake_extra_args=()):
        with self._api.step.nest("gemmlowp"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                ]
            )
            return super()._build(
                "gemmlowp",
                self.src_dir / "contrib",
                target_triple,
                options,
                use_dest_dir=False,
            )
