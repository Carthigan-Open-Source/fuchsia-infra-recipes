# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/curl"
REVISION = "refs/tags/curl-8_21_0"


class Curl(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(
        self,
        target_triple: str,
        cmake_extra_args: Sequence[str] = (),
        ssl_install_dir: Path | None = None,
        zlib_install_dir: Path | None = None,
    ) -> Path:
        platform = self._api.platform_util.platform_from_triple(target_triple)
        with self._api.step.nest("curl"):
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DBUILD_SHARED_LIBS=OFF",
                    "-DCURL_USE_OPENSSL=ON",
                    # Disable libidn2 check as we currently don't
                    # need the unicode handling in domain names.
                    "-DUSE_LIBIDN2=OFF",
                    # Disable libpsl check as we don't need
                    # advanced cookie handling for our use case.
                    "-DCURL_USE_LIBPSL=OFF",
                ]
            )
            if ssl_install_dir:
                options.extend(
                    [
                        "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON",
                        f"-DOpenSSL_ROOT={ssl_install_dir / 'lib' / 'cmake' / 'OpenSSL'}",
                    ]
                )
            if zlib_install_dir:
                options.extend(
                    [
                        f"-DZLIB_INCLUDE_DIR={zlib_install_dir / 'include'}",
                        f"-DZLIB_LIBRARY={zlib_install_dir / 'lib' / ('zs.lib' if platform.is_win else 'libz.a')}",
                    ]
                )
            return super()._build(
                "curl", self.src_dir, target_triple, options, use_dest_dir=True
            )
