# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://llvm.googlesource.com/third_party/cpp-httplib"
REVISION = "refs/tags/v0.22.0"


class Cpp_HttpLib(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(
        self,
        target_triple: str,
        cmake_extra_args: Sequence[str] = (),
        zlib_install_dir: Path | None = None,
    ) -> Path:
        platform = self._api.platform_util.platform_from_triple(target_triple)
        with self._api.step.nest("cpp-httplib"):
            src_dir = self.src_dir
            build_dir = self._api.path.start_dir.joinpath(
                f"build-cpp-httplib-{target_triple}"
            )
            install_dir = self._api.path.start_dir.joinpath(
                f"install-cpp-httplib-{target_triple}"
            )
            options = super()._common_cmake_args(target_triple)
            options.extend(cmake_extra_args)
            options.extend(
                [
                    f"-DCMAKE_INSTALL_PREFIX={install_dir}",
                    "-DHTTPLIB_USE_BROTLI_IF_AVAILABLE=OFF",
                    # TODO(fxbug.dev/125958): Enable boringssl in cpp-httplib.
                    "-DHTTPLIB_USE_OPENSSL_IF_AVAILABLE=OFF",
                    "-DHTTPLIB_REQUIRE_ZLIB=ON",
                ]
            )
            if zlib_install_dir:
                options.extend(
                    [
                        f"-DZLIB_INCLUDE_DIR={zlib_install_dir / 'include'}",
                        f"-DZLIB_LIBRARY={zlib_install_dir / 'lib' / ('zs.lib' if platform.is_win else 'libz.a')}",
                    ]
                )
            self._api.cmake(
                step_name="configure",
                src_dir=src_dir,
                build_dir=build_dir,
                build_type="Release",
                extra_args=options,
            )
            self._api.ninja(
                "install cpp-httplib",
                ["install"],
                build_dir=build_dir,
            )
            return install_dir
