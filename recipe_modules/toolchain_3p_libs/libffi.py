# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://llvm.googlesource.com/third_party/libffi"
REVISION = "refs/tags/v3.4.4"


class Libffi(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple: str) -> Path:
        with self._api.step.nest("libffi"):
            with self._api.context(cwd=self.src_dir):
                self._api.git.apply_patchfile(
                    self._resource_func(
                        "0001-Move-cfi_startproc-after-CNAME-label-857.patch"
                    )
                )
            build_dir = self._api.path.start_dir.joinpath(
                f"build-libffi-{target_triple}"
            )
            self._api.file.ensure_directory(
                f"create build dir for libffi for {target_triple}",
                build_dir,
            )
            install_dir = self._api.path.start_dir.joinpath(
                f"install-libffi-{target_triple}"
            )
            self._api.file.ensure_directory(
                f"create install dir for libffi for {target_triple}",
                install_dir,
            )
            arguments = {
                "ninja": self._api.ninja.path,
                "target_sysroot": self._sysroot_dir,
                "target_triple": target_triple,
                "compiler_wrapper": self._compiler_wrapper,
                "install_prefix": "",
            }
            arguments.update(
                self._api.toolchain.toolchain_base_args(
                    self._api.platform.name, self._toolchain_dir
                )
            )
            arguments.update(super()._common_cflags_args(target_triple=target_triple))
            with self._api.context(cwd=build_dir):
                self._api.step(
                    "configure",
                    [self.src_dir / "configure"]
                    + [
                        option.format(**arguments)
                        for option in [
                            "--prefix=",
                            "--host={target_triple}",
                            "--disable-docs",
                            "--disable-shared",
                            *super()._common_make_config_options,
                            "CPPFLAGS=--sysroot={target_sysroot} --target={target_triple}",
                            "CFLAGS={cflags} -O3 -fPIC -Wno-error=implicit-function-declaration",
                            "LDFLAGS=--sysroot={target_sysroot} --target={target_triple} {ldflags}",
                        ]
                    ],
                )
                self._api.make(
                    build_dir=build_dir,
                    args=[f"-j{self._api.platform.cpu_count}"],
                    step_name="build",
                )
                self._api.make(
                    build_dir=build_dir,
                    args=["install", f"DESTDIR={install_dir}"],
                    step_name="install",
                )
        return install_dir
