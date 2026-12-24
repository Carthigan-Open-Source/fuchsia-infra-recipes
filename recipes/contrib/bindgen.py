# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building bindgen."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.bindgen import InputProperties

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git_checkout as git_checkout_module,
    macos_sdk as macos_sdk_module,
    ninja as ninja_module,
    platform_util as platform_util_module,
    raw_result as raw_result_module,
    toolchain as toolchain_module,
    toolchain_3p_libs as toolchain_3p_libs_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    cmake: cmake_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    macos_sdk: macos_sdk_module.API
    ninja: ninja_module.API
    path: path_module.API
    platform: platform_module.API
    platform_util: platform_util_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    toolchain: toolchain_module.API
    toolchain_3p_libs: toolchain_3p_libs_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    if not props.remote:
        props.remote = "https://fuchsia.googlesource.com/third_party/github.com/rust-lang/rust-bindgen"
    if not props.revision:
        props.revision = "refs/heads/main"
    if not props.llvm_remote:
        props.llvm_remote = "https://llvm.googlesource.com/llvm-project"
    if not props.llvm_version:
        props.llvm_version = "integration"
    if not props.rust_version:
        props.rust_version = "integration"

    ninja_jobs = api.platform.cpu_count

    host_platform = api.platform_util.host
    if not (host_platform.is_linux or host_platform.is_mac):
        raise api.step.StepFailure(
            "Only Linux and macOS are supported"
        )  # pragma: no cover

    llvm_revision = props.llvm_revision
    if not llvm_revision:
        clang_pkg = f"fuchsia/third_party/clang/{host_platform.platform}"
        instance = api.cipd.describe(
            clang_pkg,
            props.llvm_version,
            test_data_tags=["git_revision:" + "a" * 40],
        )
        for tag in instance.tags:
            if tag.tag.startswith("git_revision:"):
                llvm_revision = tag.tag.removeprefix("git_revision:")
                break
        else:
            raise api.step.StepFailure(
                f"No git_revision tag found on {clang_pkg}@{props.llvm_version}"
            )  # pragma: no cover

    # Rust's host CIPD packages use a different convention than the target packages. Host uses
    # `linux-amd64` but target uses `x86_64-unknown-linux-gnu`. We'll use
    # `api.toolchain.PLATFORM_TO_TRIPLE` to do the conversion.
    cipd_host_triple = api.toolchain.PLATFORM_TO_TRIPLE[host_platform.platform].replace(
        "arm64-apple-darwin", "aarch64-apple-darwin"
    )
    cipd_dir = ensure_prebuilts(
        api,
        cipd_host_triple,
        props.rust_version,
        props.llvm_version,
    )

    llvm_dir, _llvm_rev = api.git_checkout(
        props.llvm_remote, fallback_ref=llvm_revision, step_name="checkout llvm"
    )
    bindgen_dir, bindgen_revision = api.git_checkout(
        props.remote, fallback_ref=props.revision, step_name="checkout bindgen"
    )

    with api.macos_sdk(kind="ios"):
        linux_sysroot = cipd_dir / "linux"

        if host_platform.is_linux:
            host_sysroot = linux_sysroot
        elif host_platform.is_mac:
            host_sysroot = api.macos_sdk.sysroot
        else:
            raise api.step.StepFailure("unsupported platform")  # pragma: no cover

        zlib_install_dir: config_types.Path | None = None
        ffi_install_dir: config_types.Path | None = None
        ncurses_install_dir: config_types.Path | None = None
        if host_platform.is_mac:
            with api.step.nest("build mac deps"):
                host_dep_libs = api.toolchain_3p_libs(
                    toolchain_dir=cipd_dir,
                    sysroot_dir=host_sysroot,
                )

                zlib_install_dir = host_dep_libs.zlib.build(host_platform.triple)
                ffi_install_dir = host_dep_libs.libffi.build(host_platform.triple)
                ncurses_install_dir = host_dep_libs.ncurses.build(host_platform.triple)

        staging_dir = api.path.start_dir
        llvm_build_dir = staging_dir / "llvm_build"
        api.file.ensure_directory("create llvm build dir", llvm_build_dir)

        arguments = {
            "target_triple": host_platform.triple,
            "host_triple": host_platform.triple,
            "ninja": api.ninja.path,
            "install_prefix": "",
            "target_sysroot": host_sysroot,
        }
        arguments.update(api.toolchain.toolchain_base_args(api.platform.name, cipd_dir))

        options = api.toolchain.toolchain_base_flags(api.platform.name)
        options.extend(
            [
                "-DLLVM_ENABLE_PROJECTS=clang",
                "-DLIBCLANG_BUILD_STATIC=ON",
                "-DCMAKE_BUILD_TYPE=Release",
                "-DLLVM_ENABLE_HTTPLIB=OFF",
                "-DLLVM_ENABLE_LIBCURL=OFF",
                "-DLLVM_ENABLE_LIBXML2=OFF",
                "-DLLVM_ENABLE_TERMINFO=OFF",
                "-DLLVM_ENABLE_ZLIB=OFF",
                "-DLLVM_ENABLE_ZSTD=OFF",
                "-DLLVM_ENABLE_FFI=OFF",
                "-DLLVM_DISTRIBUTIONS=",
            ]
        )

        if host_platform.is_mac:
            options.extend(
                [
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-nostdlib++ {cipd_dir / 'lib' / 'libc++.a'}"
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            )
        else:
            options.extend(
                [
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-static-libstdc++"
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            )
        env = {
            "CLANG_MODULE_CACHE_PATH": "",
        }

        with api.step.nest("clang"), api.context(env=env):
            api.cmake(
                step_name="configure",
                src_dir=llvm_dir / "llvm",
                build_dir=llvm_build_dir,
                extra_args=[option.format(**arguments) for option in options],
            )
            # Build libclang_static.
            api.ninja(
                "build",
                ["llvm-config", "llvm-libraries", "libclang_static"],
                ninja_jobs=ninja_jobs,
                build_dir=llvm_build_dir,
            )

        install_dir = staging_dir / "install"
        api.file.ensure_directory("ensure install directory", install_dir)

        cargo_env = {
            "AR": str(cipd_dir / "bin" / "llvm-ar"),
            "LIBCLANG_STATIC_PATH": str(llvm_build_dir / "lib"),
            "LLVM_CONFIG_PATH": str(llvm_build_dir / "bin" / "llvm-config"),
            "RANLIB": str(cipd_dir / "bin" / "llvm-ranlib"),
            "RUSTC": str(cipd_dir / "bin" / "rustc"),
        }

        rustflags = [
            f"-C linker={cipd_dir / 'bin' / 'clang++'}",
            f"-C link-arg=--sysroot={host_sysroot}",
            # FIXME(https://fxbug.dev/541290419): clang is now calling `__cpu_model` from
            # compiler-rt to enable some vectorized instructions, but rust doesn't link
            # `compiler-rt` by default. So we need to explicitly tell rust to link against the
            # default libraries to fix this. We should figure out how not to need this in the
            # future.
            "-Cdefault-linker-libraries=yes",
        ]

        if host_platform.is_mac:
            assert zlib_install_dir is not None
            assert ffi_install_dir is not None
            assert ncurses_install_dir is not None
            rustflags.extend(
                [
                    f"-C link-arg={cipd_dir / 'lib' / 'libc++.a'}",
                    f"-C link-arg=-L{zlib_install_dir / 'lib'}",
                    "-C link-arg=-lz",
                    f"-C link-arg=-L{ffi_install_dir / 'lib'}",
                    "-C link-arg=-lffi",
                    f"-C link-arg=-L{ncurses_install_dir / 'lib'}",
                    "-C link-arg=-lncurses",
                ]
            )

        cargo_env["RUSTFLAGS"] = " ".join(rustflags)

        cargo_args = [
            cipd_dir / "bin" / "cargo",
            "build",
            "--release",
            "--verbose",
            "--bin",
            "bindgen",
            "--no-default-features",
            "--features",
            "libcpp,logging,static",
        ]

        with api.context(cwd=bindgen_dir, env=cargo_env):
            api.step("cargo build", cargo_args)

        api.file.move(
            "move binary to install directory",
            bindgen_dir / "target" / "release" / "bindgen",
            install_dir / "bindgen",
        )

    if props.dry_run:
        api.cas_util.upload(install_dir, output_property="isolated")
    else:
        api.cipd_util.upload_package(
            props.cipd_package,
            install_dir,
            # TODO(fxbug.dev/538623500): Revert this after this is addressed in upstream.
            # search_tag={"git_revisions": f"{bindgen_revision},{llvm_revision}"},
            search_tag={"git_revisions": f"{bindgen_revision},{llvm_revision}-patch"},
        )


def ensure_prebuilts(
    api: DEPS, host_triple: str, rust_version: str, llvm_version: str
) -> config_types.Path:
    with api.context(infra_steps=True):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/clang/${platform}", llvm_version)
        pkgs.add_package("fuchsia/third_party/rust/host/${platform}", rust_version)
        pkgs.add_package(f"fuchsia/third_party/rust/target/{host_triple}", rust_version)
        if api.platform.is_linux:
            pkgs.add_package(
                "fuchsia/third_party/sysroot/linux", "integration", "linux"
            )
            # Add gnu make, which some build scripts unfortunately depend on
            pkgs.add_package("fuchsia/third_party/make/${platform}", "version:4.3")
        api.cipd.ensure(cipd_dir, pkgs)

        return cipd_dir


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    test_cipd = "fuchsia/third_party/rust_bindgen/${platform}"
    yield (
        api.test("ci_linux_x64")
        + api.platform.name("linux")
        + api.properties(
            InputProperties(
                cipd_package=test_cipd,
                dry_run=True,
            )
        )
    )
    yield (
        api.test("prod_linux_x64")
        + api.platform.name("linux")
        + api.properties(
            InputProperties(
                cipd_package=test_cipd,
                dry_run=False,
            )
        )
    )
    yield (
        api.test("prod_mac_x64")
        + api.platform.name("mac")
        + api.properties(
            InputProperties(
                cipd_package=test_cipd,
                dry_run=False,
            )
        )
    )
