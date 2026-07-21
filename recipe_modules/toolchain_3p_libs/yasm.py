# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from functools import cached_property

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/yasm"
REVISION = "7a7762c3378b277c90c7868e2361644d80083740"


class Yasm(ExternalProject):
    @cached_property
    def src_dir(self):
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple, cmake_extra_args=()):
        with self._api.step.nest("yasm"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            return super()._build(
                "yasm", self.src_dir, target_triple, options, use_dest_dir=True
            )
