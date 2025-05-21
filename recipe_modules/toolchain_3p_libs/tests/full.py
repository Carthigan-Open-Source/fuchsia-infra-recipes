# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest

DEPS = [
    "fuchsia/toolchain_3p_libs",
    "recipe_engine/path",
    "recipe_engine/platform",
]


def RunSteps(api):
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
    dep_libs.cpython.python_major_minor  # pylint: disable=pointless-statement
    dep_libs.zstd.build("x86_64-linux-gnu")
    yasm_install_dir = dep_libs.yasm.build("x86_64-pc-windows-msvc")
    dep_libs.boringssl.build(
        "x86_64-linux-gnu",
        extra_c_flags=["-Wno-foo"],
        yasm_install_dir=yasm_install_dir,
    )
    dep_libs.boringssl.build("x86_64-linux-gnu", yasm_install_dir=yasm_install_dir)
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


def GenTests(api):
    yield api.test("basic_win") + api.platform.name("win")
    yield api.test("basic_mac") + api.platform.name("mac")
