# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from functools import cached_property

from .common import ExternalProject

REPOSITORY = "https://fuchsia.googlesource.com/third_party/curl"
REVISION = "refs/tags/curl-7_82_0"


class Curl(ExternalProject):
    @cached_property
    def src_dir(self):
        return super().checkout(REPOSITORY, REVISION)

    def build(
        self,
        target_triple,
        cmake_extra_args=(),
        ssl_install_dir=None,
        zlib_install_dir=None,
    ):
        platform = self._api.platform_util.platform_from_triple(target_triple)
        with self._api.step.nest("curl"):
            with self._api.context(cwd=self.src_dir):
                self._api.git.apply_patchfile(self._resource_func("curl.patch"))
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    "-DBUILD_SHARED_LIBS=OFF",
                    "-DCURL_USE_OPENSSL=ON",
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
