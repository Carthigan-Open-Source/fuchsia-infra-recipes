# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building Crubit C++/Rust interop tools."""

from __future__ import annotations

from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.crubit import InputProperties

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    git_checkout as git_checkout_module,
    macos_sdk as macos_sdk_module,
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
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    macos_sdk: macos_sdk_module.API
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
def RunSteps(api: DEPS, props: InputProperties):
    if not props.remote:
        props.remote = (
            "https://fuchsia.googlesource.com/third_party/github.com/google/crubit"
        )
    if not props.revision:
        props.revision = "refs/heads/main"
    if not props.llvm_version:
        props.llvm_version = "integration"
    if not props.rust_version:
        props.rust_version = "integration"

    host_platform = api.platform_util.host
    if not (host_platform.is_linux or host_platform.is_mac):  # pragma: no cover
        raise api.step.StepFailure("Only Linux and macOS are supported")

    rust_pkg = f"fuchsia/third_party/rust/host/{host_platform.platform}"
    instance = api.cipd.describe(
        rust_pkg,
        props.rust_version,
        test_data_tags=[f"git_revisions:{'a' * 40},{'b' * 40}"],
    )
    for tag in instance.tags:
        if tag.tag.startswith("git_revisions:"):
            rust_revision, llvm_revision = tag.tag.removeprefix("git_revisions:").split(
                ",", 2
            )
            break
    else:
        raise api.step.StepFailure(
            f"No git_revisions tag found on {rust_pkg}@{props.rust_version}"
        )  # pragma: no cover

    # Rust's host CIPD packages use a different convention than the target
    # packages. Host uses `linux-amd64` but target uses
    # `x86_64-unknown-linux-gnu`. We'll use `api.toolchain.PLATFORM_TO_TRIPLE`
    # to do the conversion.
    cipd_host_triple = api.toolchain.PLATFORM_TO_TRIPLE[host_platform.platform].replace(
        "arm64-apple-darwin", "aarch64-apple-darwin"
    )
    cipd_dir = ensure_prebuilts(
        api,
        cipd_host_triple,
        f"git_revisions:{rust_revision},{llvm_revision}",
        props.llvm_version,
    )

    crubit_dir, crubit_revision = api.git_checkout(
        props.remote, fallback_ref=props.revision, step_name="checkout crubit"
    )

    with api.macos_sdk(kind="ios"):
        linux_sysroot = cipd_dir / "linux"

        if host_platform.is_linux:
            host_sysroot = linux_sysroot
        elif host_platform.is_mac:
            host_sysroot = api.macos_sdk.sysroot
        else:  # pragma: no cover
            raise api.step.StepFailure("unsupported platform")

        host_dep_libs = api.toolchain_3p_libs(
            toolchain_dir=cipd_dir,
            sysroot_dir=host_sysroot,
        )
        zlib_install_dir = host_dep_libs.zlib.build(host_platform.triple)
        zstd_install_dir = host_dep_libs.zstd.build(host_platform.triple)

        staging_dir = api.path.start_dir
        install_dir = staging_dir / "install"
        api.file.ensure_directory("ensure install directory", install_dir)
        api.file.ensure_directory("ensure bin directory", install_dir / "bin")

        rustflags = [
            f"-Clinker={cipd_dir / 'bin' / 'clang++'}",
            f"-Clink-arg=--sysroot={host_sysroot}",
            f"-L{cipd_dir / 'lib'}",
            f"-L{zlib_install_dir / 'lib'}",
            f"-L{zstd_install_dir / 'lib'}",
        ]

        if host_platform.is_linux:
            rustflags.extend(
                [
                    "-Clink-arg=-Wl,-z,origin",
                    "-Clink-arg=-Wl,-rpath,$ORIGIN/../lib",
                    "-Clink-arg=-static-libstdc++",
                ]
            )
        elif host_platform.is_mac:
            rustflags.extend(
                [
                    "-Clink-arg=-Wl,-rpath,@loader_path/../lib",
                    "-Zosx-rpath-install-name",
                    f"-Clink-arg={cipd_dir / 'lib' / 'libc++.a'}",
                ]
            )

        cargo_env = {
            "AR": cipd_dir / "bin" / "llvm-ar",
            "RANLIB": cipd_dir / "bin" / "llvm-ranlib",
            "RUSTC": cipd_dir / "bin" / "rustc",
            "CARGO_ENCODED_RUSTFLAGS": "\x1f".join(rustflags),
        }

        bin_name = "cc_bindings_from_rs"
        cargo_args = [
            cipd_dir / "bin" / "cargo",
            "build",
            "--release",
            "--verbose",
            "--locked",
            "--manifest-path",
            crubit_dir
            / "cargo"
            / "cc_bindings_from_rs"
            / "cc_bindings_from_rs"
            / "Cargo.toml",
            "--bin",
            bin_name,
        ]

        with api.context(cwd=crubit_dir, env=cargo_env):
            api.step("cargo build", cargo_args)

        api.file.copy(
            f"copy {bin_name} to install directory",
            crubit_dir / "target" / "release" / bin_name,
            install_dir / "bin" / bin_name,
        )
        api.step(
            "strip cc_bindings_from_rs",
            [
                cipd_dir / "bin" / "llvm-strip",
                install_dir / "bin" / bin_name,
            ],
        )

        api.file.ensure_directory("ensure lib directory", install_dir / "lib")
        lib_pattern = "*.dylib" if host_platform.is_mac else "*.so"
        for lib in api.file.glob_paths(
            "glob rustc shared libraries",
            cipd_dir / "lib",
            lib_pattern,
            test_data=[
                cipd_dir
                / "lib"
                / (
                    "librustc_driver-test.dylib"
                    if host_platform.is_mac
                    else "librustc_driver-test.so"
                )
            ],
        ):
            api.file.copy(
                f"copy {lib.name} to install lib directory",
                lib,
                install_dir / "lib" / lib.name,
            )

        api.file.copytree(
            "copy support directory to install directory",
            crubit_dir / "support",
            install_dir / "support",
        )

    if props.dry_run:
        api.cas_util.upload(install_dir, output_property="isolated")
    else:
        revisions = f"{crubit_revision},{rust_revision},{llvm_revision}"
        api.cipd_util.upload_package(
            props.cipd_package,
            install_dir,
            search_tag={"git_revisions": revisions},
        )


def ensure_prebuilts(api: DEPS, host_triple, rust_version, llvm_version):
    with api.context(infra_steps=True):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/clang/${platform}", llvm_version)
        pkgs.add_package("fuchsia/third_party/rust/host/${platform}", rust_version)
        pkgs.add_package("fuchsia/third_party/rustc-dev/${platform}", rust_version)
        pkgs.add_package(f"fuchsia/third_party/rust/target/{host_triple}", rust_version)
        if api.platform.is_linux:
            pkgs.add_package(
                "fuchsia/third_party/sysroot/linux", "integration", "linux"
            )
        api.cipd.ensure(cipd_dir, pkgs)

        return cipd_dir


def GenTests(api: TEST_DEPS):
    test_cipd = "fuchsia/third_party/crubit/${platform}"
    yield (
        api.test("ci_linux_x64")
        + api.platform.name("linux")
        + api.properties(
            cipd_package=test_cipd,
            dry_run=True,
        )
    )
    yield (
        api.test("prod_linux_x64")
        + api.platform.name("linux")
        + api.properties(
            cipd_package=test_cipd,
            dry_run=False,
        )
    )
    yield (
        api.test("prod_mac_x64")
        + api.platform.name("mac")
        + api.properties(
            cipd_package=test_cipd,
            dry_run=False,
        )
    )
