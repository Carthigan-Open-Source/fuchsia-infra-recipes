# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from functools import cached_property

from .common import ExternalProject

REPOSITORY = "https://boringssl.googlesource.com/boringssl"
REVISION = "0.20260713.0"  # Official boringssl tag.
GIT_VERSION = "version:2@2.35.1.chromium.8"


class BoringSSL(ExternalProject):
    def __init__(self, instance):
        self._git_path = None
        self._nasm_bin_path = None
        super().__init__(instance)

    @property
    def _git_bin_dir(self):
        if not self._git_path:
            self._git_path = self._api.path.start_dir / "git"
            pkgs = self._api.cipd.EnsureFile()
            pkgs.add_package("infra/3pp/tools/git/${platform}", GIT_VERSION)
            self._api.cipd.ensure(self._git_path, pkgs)
        return self._git_path

    @property
    def _nasm_bin_dir(self):
        if not self._nasm_bin_path:
            self._nasm_bin_path = self._api.path.start_dir / "nasm"
            pkgs = self._api.cipd.EnsureFile()
            pkgs.add_package("infra/3pp/tools/nasm/${platform}", "latest")
            self._api.cipd.ensure(self._nasm_bin_path, pkgs)
        return self._nasm_bin_path

    @cached_property
    def src_dir(self):
        return super().checkout(REPOSITORY, REVISION)

    def generate_openssl_version_file(self, build_dir):
        # Workaround for CMake's version requirements on OpenSSL
        # We may need to patch boringssl to generate the version
        # file at build time in the future.
        self._api.file.write_text(
            name="Write dummy version file",
            dest=build_dir / "lib" / "cmake" / "OpenSSL" / "OpenSSLConfigVersion.cmake",
            text_data="""# OpenSSLConfigVersion.cmake for BoringSSL
set(PACKAGE_VERSION "3.0.0")
set(PACKAGE_VERSION_COMPATIBLE TRUE)
set(PACKAGE_VERSION_EXACT TRUE)""",
        )

    def build(
        self,
        target_triple,
        cmake_extra_args=(),
        extra_c_flags=(),
    ):
        with self._api.step.nest("boringssl"):
            # TODO(fxbug.dev/427289805): This is required due to a CMake limitation but
            # it is brittle and may break with future BoringSSL updates. We should look
            # into alternatives that don't require patching BoringSSL.
            if not self._api.platform.is_win:
                # This workaround is not needed on Windows as msvc driver will always
                # include C++ libs.
                with self._api.context(cwd=self.src_dir):
                    self._api.git.apply_patchfile(
                        self._resource_func("boringssl_cxx.patch")
                    )
            # BoringSSL requires muti-threads library. However, this dependency
            # is specified in the exported CMake config files. When the other
            # project imports BoringSSL but didn't explicitly use `find_package(Threads)`
            # before hand, the CMake configure step will fail. This patch adds
            # `find_dependency(Threads)` to BoringSSL's exports.
            with self._api.context(cwd=self.src_dir):
                self._api.git.apply_patchfile(
                    self._resource_func("boringssl_threads.patch")
                )
            options = super()._common_cmake_args(target_triple)
            # The sysroot pinned by the LLVM builders is missing NT_ARM_SYSTEM_CALL symbol,
            # causing build failures on aarch64. See fxbug.dev/431068065.
            options.append("-DBUILD_TESTING=OFF")
            options.extend(cmake_extra_args)
            if self._api.platform.is_win:
                options.append(
                    f"-DCMAKE_ASM_NASM_COMPILER={self._nasm_bin_dir / 'bin' / 'nasm.exe'}"
                )
                options.append(
                    f"-DPERL_EXECUTABLE={self._git_bin_dir / 'usr' / 'bin' / 'perl.exe'}"
                )

            build_dir = super()._build(
                "boringssl",
                self.src_dir,
                target_triple,
                options,
                extra_c_flags,
                use_dest_dir=True,
            )
            self.generate_openssl_version_file(build_dir)
            return build_dir
