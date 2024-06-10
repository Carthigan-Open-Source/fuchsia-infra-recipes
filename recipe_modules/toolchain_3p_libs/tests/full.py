# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest

DEPS = [
    "fuchsia/toolchain_3p_libs",
    "recipe_engine/path",
]


def RunSteps(api):
    api.toolchain_3p_libs.set_source_manifest(Manifest())
    api.toolchain_3p_libs.set_compiler_wrapper(
        api.path.start_dir.joinpath("goma", "gomacc")
    )
    api.toolchain_3p_libs.libxml2.build("x86_64-linux-gnu")
    api.toolchain_3p_libs.zlib.build("x86_64-linux-gnu")
    api.toolchain_3p_libs.zstd.build("x86_64-linux-gnu")
    api.toolchain_3p_libs.boringssl.build("x86_64-linux-gnu")
    api.toolchain_3p_libs.curl.build(
        "x86_64-linux-gnu",
        ssl_install_dir=api.path.start_dir.joinpath("boringssl_install"),
        zlib_install_dir=api.path.start_dir.joinpath("zlib_install"),
    )
    api.toolchain_3p_libs.cpp_httplib.build(
        "x86_64-linux-gnu", zlib_install_dir=api.path.start_dir.joinpath("zlib_install")
    )
    api.toolchain_3p_libs.set_toolchain_dir(
        api.path.start_dir.joinpath("toolchain", "bin")
    )
    api.toolchain_3p_libs.set_sysroot_dir(
        api.path.start_dir.joinpath("sysroot", "linux")
    )


def GenTests(api):
    yield api.test("basic")
