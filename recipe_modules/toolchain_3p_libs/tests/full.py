# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest

from RECIPE_MODULES.fuchsia import toolchain_3p_libs as toolchain_3p_libs_module
from RECIPE_MODULES.recipe_engine import (
    path as path_module,
    platform as platform_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    path: path_module.API
    toolchain_3p_libs: toolchain_3p_libs_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    platform: platform_module.TEST_API


def RunSteps(api: DEPS) -> None:
    dep_libs = api.toolchain_3p_libs(
        manifest=Manifest(),
        compiler_wrapper=api.path.start_dir.joinpath("goma", "gomacc"),
    )
    ncurses_install_dir = dep_libs.ncurses.build("x86_64-apple-darwin")
    libedit_install_dir = dep_libs.libedit.build(
        "x86_64-linux-gnu", ncurses_install_dir
    )
    libffi_install_dir = dep_libs.libffi.build("x86_64-linux-gnu")
    dep_libs.libxml2.build("x86_64-linux-gnu")
    zlib_install_dir = dep_libs.zlib.build("x86_64-linux-gnu")
    dep_libs.cpython.build(
        "x86_64-linux-gnu",
        libedit_install_dir,
        libffi_install_dir,
        ncurses_install_dir,
        zlib_install_dir,
    )
    dep_libs.cpython.python_major_minor  # noqa: B018
    dep_libs.zstd.build("x86_64-linux-gnu")
    dep_libs.yasm.build("x86_64-pc-windows-msvc")
    dep_libs.boringssl.build(
        "x86_64-linux-gnu",
        extra_c_flags=["-Wno-foo"],
    )
    dep_libs.boringssl.build("x86_64-linux-gnu")
    dep_libs.curl.build(
        "x86_64-linux-gnu",
        ssl_install_dir=api.path.start_dir.joinpath("boringssl_install"),
        zlib_install_dir=api.path.start_dir.joinpath("zlib_install"),
    )
    dep_libs.curl.build(
        "x86_64-apple-darwin",
        ssl_install_dir=api.path.start_dir.joinpath("boringssl_install"),
        zlib_install_dir=api.path.start_dir.joinpath("zlib_install"),
    )
    dep_libs.cpp_httplib.build(
        "x86_64-linux-gnu", zlib_install_dir=api.path.start_dir.joinpath("zlib_install")
    )
    dep_libs.opencsd.build(
        "x86_64-linux-gnu",
    )
    absl_install_dir = dep_libs.absl.build("x86_64-linux-gnu")
    dep_libs.protobuf.build(
        "x86_64-linux-gnu",
        absl_install_dir=absl_install_dir,
        zlib_install_dir=zlib_install_dir,
    )
    cpuinfo_install_dir = dep_libs.cpuinfo.build("x86_64-linux-gnu")
    eigen_install_dir = dep_libs.eigen.build("x86_64-linux-gnu")
    flatbuffers_install_dir = dep_libs.flatbuffers.build("x86_64-linux-gnu")
    gemmlowp_install_dir = dep_libs.gemmlowp.build("x86_64-linux-gnu")
    neon2sse_install_dir = dep_libs.neon2sse.build("x86_64-linux-gnu")
    ruy_install_dir = dep_libs.ruy.build(
        "x86_64-linux-gnu", cpuinfo_install_dir=cpuinfo_install_dir
    )
    dep_libs.tensorflow.build(
        "x86_64-linux-gnu",
        cpuinfo_install_dir=cpuinfo_install_dir,
        ruy_install_dir=ruy_install_dir,
        absl_install_dir=absl_install_dir,
        eigen_install_dir=eigen_install_dir,
        neon2sse_install_dir=neon2sse_install_dir,
        flatbuffers_install_dir=flatbuffers_install_dir,
        gemmlowp_install_dir=gemmlowp_install_dir,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic_win") + api.platform.name("win")
    yield api.test("basic_mac") + api.platform.name("mac")
