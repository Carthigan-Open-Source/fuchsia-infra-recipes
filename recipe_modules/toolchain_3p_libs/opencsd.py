# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://llvm.googlesource.com/third_party/OpenCSD/"
REVISION = "refs/heads/ocsd-main-1.8.3-rc1"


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
            import re

            version_header = self.src_dir.joinpath(
                "decoder", "include", "opencsd", "ocsd_if_version.h"
            )
            content = self._api.file.read_text(
                "read ocsd_if_version.h",
                version_header,
                test_data='#define OCSD_VER_STRING "1.8.3-rc1"',
            )
            new_content = re.sub(
                r'(#define\s+OCSD_VER_STRING\s+"[0-9]+\.[0-9]+\.[0-9]+)-[^"]+(")',
                r"\1\2",
                content,
            )
            self._api.file.write_text(
                "write ocsd_if_version.h", version_header, new_content
            )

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
