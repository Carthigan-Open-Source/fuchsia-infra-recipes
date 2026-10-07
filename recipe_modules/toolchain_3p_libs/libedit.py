# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://llvm.googlesource.com/third_party/libedit"
REVISION = "refs/tags/v20221030-3.1"


class Libedit(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    def build(self, target_triple: str, ncurses_install_dir: Path) -> Path:
        with self._api.step.nest("libedit"):
            build_dir = self._api.path.start_dir.joinpath(
                f"build-libedit-{target_triple}"
            )
            self._api.file.ensure_directory(
                f"create build dir for libedit for {target_triple}",
                build_dir,
            )
            install_dir = self._api.path.start_dir.joinpath(
                f"install-libedit-{target_triple}"
            )
            self._api.file.ensure_directory(
                f"create install dir for libedit for {target_triple}",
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
                # Git does preserve timestamps, so the configure script attempts to re-run autotools.
                # See https://www.gnu.org/software/automake/manual/html_node/CVS.html
                self._api.step(
                    "touch generated files",
                    [
                        "touch",
                        self.src_dir / "aclocal.m4",
                        self.src_dir / "configure",
                        self.src_dir / "config.h.in",
                        *self._api.file.glob_paths(
                            "find makefiles", self.src_dir, "**/Makefile.in"
                        ),
                    ],
                )
                self._api.step(
                    "configure",
                    [self.src_dir / "configure"]
                    + [
                        option.format(**arguments)
                        for option in [
                            "--prefix=",
                            "--host={target_triple}",
                            "--with-pic",
                            "--disable-shared",
                            *super()._common_make_config_options,
                            "CPPFLAGS=--sysroot={target_sysroot} --target={target_triple}"
                            + f" -I{ncurses_install_dir / 'include'} -I{ncurses_install_dir / 'include' / 'ncurses'}",
                            "CFLAGS=-O3 {cflags}",
                            "LDFLAGS=--sysroot={target_sysroot} --target={target_triple} {ldflags}"
                            + f" -L{ncurses_install_dir / 'lib'}",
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
