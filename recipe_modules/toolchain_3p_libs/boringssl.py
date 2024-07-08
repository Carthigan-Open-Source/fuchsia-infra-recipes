# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from .common import ExternalProject
from functools import cached_property

REPOSITORY = "https://boringssl.googlesource.com/boringssl"
REVISION = "01d195bd03bfff54dc99c0df0858197c71d35417"


class BoringSSL(ExternalProject):
    @cached_property
    def src_dir(self):
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple, cmake_extra_args=()):
        with self._api.step.nest("boringssl"):
            options = super()._comon_cmake_args()
            options.extend(cmake_extra_args)

            return super()._build(
                "boringssl", self.src_dir, target_triple, options, use_dest_dir=True
            )
