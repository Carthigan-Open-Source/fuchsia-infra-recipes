# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property
from typing import TYPE_CHECKING

from recipe_engine.config_types import Path

from .common import ExternalProject

if TYPE_CHECKING:
    from .api import Toolchain3PLibs

REPOSITORY = "https://boringssl.googlesource.com/boringssl"
REVISION = "619e6bc3deda4e0d2fe4ad3fc439ae4fc1e00caf"
GIT_VERSION = "version:2@2.35.1.chromium.8"


class BoringSSL(ExternalProject):
    def __init__(self, instance: Toolchain3PLibs) -> None:
        self._git_path = None
        self._nasm_bin_path = None
        self._patched = False
        super().__init__(instance)

    @property
    def _git_bin_dir(self) -> Path:
        if not self._git_path:
            self._git_path = self._api.path.start_dir / "git"
            pkgs = self._api.cipd.EnsureFile()
            pkgs.add_package("infra/3pp/tools/git/${platform}", GIT_VERSION)
            self._api.cipd.ensure(self._git_path, pkgs)
        return self._git_path

    @property
    def _nasm_bin_dir(self) -> Path:
        if not self._nasm_bin_path:
            self._nasm_bin_path = self._api.path.start_dir / "nasm"
            pkgs = self._api.cipd.EnsureFile()
            pkgs.add_package("infra/3pp/tools/nasm/${platform}", "latest")
            self._api.cipd.ensure(self._nasm_bin_path, pkgs)
        return self._nasm_bin_path

    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(
        self,
        target_triple: str,
        cmake_extra_args: Sequence[str] = (),
        extra_c_flags: Sequence[str] = (),
    ) -> Path:
        with self._api.step.nest("boringssl"):
            # TODO(fxbug.dev/427289805): This is required due to a CMake limitation but
            # it is brittle and may break with future BoringSSL updates. We should look
            # into alternatives that don't require patching BoringSSL.
            if not self._api.platform.is_win and not self._patched:
                # This workaround is not needed on Windows as msvc driver will always
                # include C++ libs.
                with self._api.context(cwd=self.src_dir):
                    self._api.git.apply_patchfile(
                        self._resource_func("boringssl_cxx.patch")
                    )
                self._patched = True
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

            return super()._build(
                "boringssl",
                self.src_dir,
                target_triple,
                options,
                extra_c_flags,
                use_dest_dir=True,
            )
