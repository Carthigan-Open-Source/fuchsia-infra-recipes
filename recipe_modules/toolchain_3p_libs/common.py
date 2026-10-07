# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable
from functools import cached_property
from typing import TYPE_CHECKING

from recipe_engine.config_types import Path

if TYPE_CHECKING:
    from .api import Toolchain3PLibs


class ExternalProject:
    def __init__(self, instance: Toolchain3PLibs) -> None:
        self._api = instance._api
        self._toolchain_dir = instance.toolchain_dir
        self._sysroot_dir = instance.sysroot_dir
        self._manifest = instance._manifest
        self._compiler_wrapper = instance._compiler_wrapper
        self._resource_func = instance._resource_func

    def checkout(self, git: str, ref: str) -> Path:
        checkout_dir, revision = self._api.git_checkout(git, revision=ref)
        if self._manifest:
            git_checkout = self._manifest.directories[str(checkout_dir)].git_checkout
            git_checkout.repo_url = git
            git_checkout.revision = revision
        return checkout_dir

    def _common_cmake_args(self, target_triple: str) -> list[str]:
        # TODO: replace it with toolchain file.
        arguments = {
            "ninja": self._api.ninja.path,
            "target_sysroot": self._sysroot_dir,
            "compiler_wrapper": self._compiler_wrapper,
            "install_prefix": "",
        }
        arguments.update(
            self._api.toolchain.toolchain_base_args(
                self._api.platform.name, self._toolchain_dir
            )
        )
        options = self._api.toolchain.toolchain_base_flags(self._api.platform.name)
        target_platform = self._api.platform_util.platform_from_triple(target_triple)
        if target_platform.is_win:
            options.extend(
                [
                    "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded",
                    # The above flag was added in CMake 3.15, but some
                    # dependencies have earlier minimum versions. This policy
                    # switch applies the above flag to these as well.
                    "-DCMAKE_POLICY_DEFAULT_CMP0091=NEW",
                ]
            )
        elif target_platform.is_mac:
            options.extend(
                [
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-nostdlib++ {self._toolchain_dir.joinpath('lib', 'libc++.a')}"
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            )
        if self._compiler_wrapper:
            options.extend(self._api.toolchain.compiler_wrapper_flags())
        return [option.format(**arguments) for option in options]

    @cached_property
    def _common_make_config_options(self) -> list[str]:
        return [
            "CC={cc}",
            "CXX={cxx}",
            "AR={ar}",
            "LD={ld}",
            "RANLIB={ranlib}",
            "NM={nm}",
            "STRIP={strip}",
            "OBJCOPY={objcopy}",
        ]

    def _common_cflags_args(self, target_triple: str) -> dict[str, str]:
        arguments = {
            "cflags": "",
            "cxxflags": "",
            "ldflags": "",
        }
        target_platform = self._api.platform_util.platform_from_triple(target_triple)
        if target_platform.is_mac:
            arguments.update(
                {
                    "cflags": "-mmacosx-version-min=10.13",
                    "cxxflags": "-mmacosx-version-min=10.13",
                    "ldflags": "-nostdlib++ "
                    + str(self._toolchain_dir / "lib" / "libc++.a"),
                }
            )
        return arguments

    def _build(
        self,
        name: str,
        src_dir: Path,
        target_triple: str,
        cmake_args: list[str],
        extra_c_flags: Iterable[str] = (),
        use_dest_dir: bool = True,
    ) -> Path:
        platform = self._api.platform_util.platform_from_triple(target_triple)
        cmake_args = cmake_args[:]
        c_flags = [f"--target={target_triple}"]
        c_flags.extend(extra_c_flags)
        if platform.is_mac:
            c_flags.append("-mmacosx-version-min=10.13")
        c_flags = " ".join(c_flags)
        cmake_args.extend(
            [
                f"-DCMAKE_C_FLAGS={c_flags}",
                f"-DCMAKE_CXX_FLAGS={c_flags}",
                f"-DCMAKE_ASM_FLAGS={c_flags}",
            ]
        )
        build_dir = self._api.path.start_dir.joinpath(f"build-{name}-{target_triple}")
        self._api.file.ensure_directory(
            f"create build dir for {name} for {target_triple}",
            build_dir,
        )
        install_dir = self._api.path.start_dir.joinpath(
            f"install-{name}-{target_triple}"
        )
        self._api.file.ensure_directory(
            f"create install dir for {name} for {target_triple}",
            install_dir,
        )
        self._api.cmake.build_with_ninja(
            src_dir=src_dir,
            build_type="Release",
            extra_args=(
                cmake_args
                if use_dest_dir
                else cmake_args
                + [
                    f"-DCMAKE_INSTALL_PREFIX={install_dir}",
                ]
            ),
            build_dir=build_dir,
            install_dir=install_dir if use_dest_dir else None,
        )
        return install_dir
