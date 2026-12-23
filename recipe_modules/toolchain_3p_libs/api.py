# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Callable
from functools import cached_property
from typing import TYPE_CHECKING

from recipe_engine import config_types, recipe_api

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest

from .absl import Absl
from .boringssl import BoringSSL
from .cpp_httplib import Cpp_HttpLib
from .cpuinfo import CpuInfo
from .cpython import CPython
from .curl import Curl
from .eigen import Eigen
from .flatbuffers import Flatbuffers
from .gemmlowp import Gemmlowp
from .libedit import Libedit
from .libffi import Libffi
from .libxml2 import Libxml2
from .ncurses import Ncurses
from .neon2sse import Neon2SSE
from .opencsd import OpenCSD
from .protobuf import Protobuf
from .ruy import Ruy
from .tensorflow import TensorFlow
from .yasm import Yasm
from .zlib import Zlib
from .zstd import Zstd

if TYPE_CHECKING:
    from . import DEPS

# TODO(haowei): Implement support for mac and win


class Toolchain3PLibs:
    def __init__(
        self,
        instance: DEPS,
        toolchain_dir: config_types.Path | None,
        sysroot_dir: config_types.Path | str | None,
        manifest: Manifest | None,
        compiler_wrapper: config_types.Path | str | None,
        resource_func: Callable[..., config_types.Path],
    ) -> None:
        self._api = instance
        self._toolchain_dir = toolchain_dir
        self._sysroot_dir = sysroot_dir
        self._manifest = manifest
        self._compiler_wrapper = compiler_wrapper
        self._resource_func = resource_func

    @cached_property
    def toolchain_dir(self) -> config_types.Path:
        if not self._toolchain_dir:
            with self._api.step.nest("ensure clang"):
                cipd_dir = self._api.path.start_dir.joinpath("cipd")
                pkgs = self._api.cipd.EnsureFile()
                pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
                self._api.cipd.ensure(cipd_dir, pkgs)
                self._toolchain_dir = cipd_dir
        return self._toolchain_dir

    @cached_property
    def sysroot_dir(self) -> config_types.Path | str:
        if not self._sysroot_dir:
            with self._api.step.nest("ensure sysroot"):
                cipd_dir = self._api.path.start_dir.joinpath("cipd")
                pkgs = self._api.cipd.EnsureFile()
                pkgs.add_package(
                    "fuchsia/third_party/sysroot/linux", "integration", "linux"
                )
                self._api.cipd.ensure(cipd_dir, pkgs)
                self._sysroot_dir = cipd_dir.joinpath("linux")
        return self._sysroot_dir

    @cached_property
    def absl(self) -> Absl:
        return Absl(instance=self)

    @cached_property
    def boringssl(self) -> BoringSSL:
        return BoringSSL(instance=self)

    @cached_property
    def cpp_httplib(self) -> Cpp_HttpLib:
        return Cpp_HttpLib(instance=self)

    @cached_property
    def cpuinfo(self) -> CpuInfo:
        return CpuInfo(instance=self)

    @cached_property
    def cpython(self) -> CPython:
        return CPython(instance=self)

    @cached_property
    def curl(self) -> Curl:
        return Curl(instance=self)

    @cached_property
    def eigen(self) -> Eigen:
        return Eigen(instance=self)

    @cached_property
    def flatbuffers(self) -> Flatbuffers:
        return Flatbuffers(instance=self)

    @cached_property
    def gemmlowp(self) -> Gemmlowp:
        return Gemmlowp(instance=self)

    @cached_property
    def libedit(self) -> Libedit:
        return Libedit(instance=self)

    @cached_property
    def libffi(self) -> Libffi:
        return Libffi(instance=self)

    @cached_property
    def libxml2(self) -> Libxml2:
        return Libxml2(instance=self)

    @cached_property
    def ncurses(self) -> Ncurses:
        return Ncurses(instance=self)

    @cached_property
    def neon2sse(self) -> Neon2SSE:
        return Neon2SSE(instance=self)

    @cached_property
    def opencsd(self) -> OpenCSD:
        return OpenCSD(instance=self)

    @cached_property
    def protobuf(self) -> Protobuf:
        return Protobuf(instance=self)

    @cached_property
    def ruy(self) -> Ruy:
        return Ruy(instance=self)

    @cached_property
    def tensorflow(self) -> TensorFlow:
        return TensorFlow(instance=self)

    @cached_property
    def yasm(self) -> Yasm:
        return Yasm(instance=self)

    @cached_property
    def zlib(self) -> Zlib:
        return Zlib(instance=self)

    @cached_property
    def zstd(self) -> Zstd:
        return Zstd(instance=self)


class Toolchain3PLibsApi(recipe_api.RecipeApi):
    """APIs for building common libraries which use cmake build systems"""

    m: DEPS

    def __call__(
        self,
        toolchain_dir: config_types.Path | None = None,
        sysroot_dir: config_types.Path | str | None = None,
        manifest: Manifest | None = None,
        compiler_wrapper: config_types.Path | str | None = None,
    ) -> Toolchain3PLibs:
        return Toolchain3PLibs(
            instance=self.m,
            toolchain_dir=toolchain_dir,
            sysroot_dir=sysroot_dir,
            manifest=manifest,
            compiler_wrapper=compiler_wrapper,
            resource_func=self.resource,
        )
