# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from functools import cached_property

from recipe_engine.config_types import Path

from .common import ExternalProject

REPOSITORY = "https://llvm.googlesource.com/third_party/cpython"
REVISION = "refs/tags/v3.11.4"


class CPython(ExternalProject):
    @cached_property
    def src_dir(self) -> Path:
        return super().checkout(REPOSITORY, REVISION)

    @cached_property
    def python_major_minor(self) -> str:
        return (
            f"python{'.'.join(REVISION.rsplit('/', maxsplit=1)[1][1:].split('.')[:2])}"
        )

    def build(
        self,
        target_triple: str,
        libedit_install_dir: Path,
        libffi_install_dir: Path,
        ncurses_install_dir: Path,
        zlib_install_dir: Path,
    ) -> Path:
        with self._api.step.nest("cpython"):
            build_dir = self._api.path.start_dir.joinpath(
                f"build-cpython-{target_triple}"
            )
            self._api.file.ensure_directory(
                f"create build dir for cpython for {target_triple}",
                build_dir,
            )
            install_dir = self._api.path.start_dir.joinpath(
                f"install-cpython-{target_triple}"
            )
            self._api.file.ensure_directory(
                f"create install dir for cpython for {target_triple}",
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

            # Rpath works differently on Darwin, and Python's Makefile already includes
            # irrevocable handling of it that precludes a portable installation. Patch
            # the Makefile to set up a relative dylib search.
            if self._api.platform.is_mac:
                with self._api.context(cwd=self.src_dir):
                    self._api.git.apply_patchfile(
                        self._resource_func("cpython-darwin.patch")
                    )

            # These directories have their include and lib directories added formulaically.
            dep_dirs = [
                libedit_install_dir,
                libffi_install_dir,
                ncurses_install_dir,
                zlib_install_dir,
            ]

            include_args = "--sysroot={target_sysroot} " + " ".join(
                [f"-I{dep_dir / 'include'}" for dep_dir in dep_dirs]
                + [f"-I{ncurses_install_dir / 'include' / 'ncurses'}"]
            )

            cpython_ldflags = ""
            if not self._api.platform.is_mac:
                cpython_ldflags = "-Wl,-rpath,'$$ORIGIN'/../lib "
            cpython_ldflags += "--sysroot={target_sysroot} " + " ".join(
                [f"-L{dep_dir / 'lib'}" for dep_dir in dep_dirs]
            )

            with self._api.context(cwd=build_dir):
                self._api.step(
                    "configure",
                    [self.src_dir / "configure"]
                    + [
                        option.format(**arguments)
                        for option in [
                            f"--prefix={install_dir}",
                            "--enable-shared",
                            "--enable-optimizations",
                            "--with-readline=editline",
                            *super()._common_make_config_options,
                            f"CPPFLAGS={include_args}",
                            # On Darwin CPPFLAGS isn't forwarded to the module build.
                            f"CFLAGS=-O3 {include_args} " + "{cflags}",
                            f"LDFLAGS={cpython_ldflags} " + "{ldflags}",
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
                    args=["install"],
                    step_name="install",
                )
                self._api.step(
                    "install packaging",
                    [
                        install_dir / "bin" / "python3",
                        "-m",
                        "pip",
                        "install",
                        "--no-deps",
                        self._resource_func("packaging-24.0-py3-none-any.whl"),
                    ],
                )
        return install_dir
