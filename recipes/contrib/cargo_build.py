# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building and uploading a cargo project's main binary to CIPD."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.cargo_build import InputProperties

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    git_checkout as git_checkout_module,
    macos_sdk as macos_sdk_module,
    platform_util as platform_util_module,
    raw_result as raw_result_module,
    toolchain as toolchain_module,
)
from RECIPE_MODULES.fuchsia.platform_util.api import Platform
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


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

# we need clang for some package's buildscripts
CLANG_PKG = ("fuchsia/third_party/clang/${platform}", "integration")
# TODO(fxbug.dev/73442) use `integration` instead of `latest` for the rust package
RUST_HOST_PKG = ("fuchsia/third_party/rust/host/${platform}", "latest")


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    cipd_dir = api.path.start_dir / "cipd"
    host_platform = api.cipd_util.platform_name
    host_triple = api.toolchain.PLATFORM_TO_TRIPLE[host_platform].replace(
        "arm64-apple-darwin", "aarch64-apple-darwin"
    )
    with api.context(infra_steps=True):
        pkgs = api.cipd.EnsureFile()
        for pkg in [CLANG_PKG, RUST_HOST_PKG]:
            pkgs.add_package(*pkg)

        # Add the Rust target package based on the current host
        pkgs.add_package(f"fuchsia/third_party/rust/target/{host_triple}", "latest")
        # Add gnu make, which some build scripts unfortunately depend on
        pkgs.add_package("fuchsia/third_party/make/${platform}", "version:4.3")
        if api.platform.is_linux:
            pkgs.add_package(
                "fuchsia/third_party/sysroot/linux", "integration", "sysroot"
            )

        api.cipd.ensure(cipd_dir, pkgs)

    src_dir, revision = api.git_checkout(props.remote)

    install_dir = api.path.start_dir / "install"
    tmp_dir = api.path.start_dir / "tmp"
    api.file.ensure_directory("ensure tmp directory", tmp_dir)

    additional_env = {
        "CC": str(tmp_dir / "cc-wrapper"),
        "CXX": str(tmp_dir / "cxx-wrapper"),
        "AR": str(cipd_dir.joinpath("bin", "llvm-ar")),
        "ASM": str(tmp_dir / "asm-wrapper"),
        "RANLIB": str(cipd_dir.joinpath("bin", "llvm-ranlib")),
        "LD": str(tmp_dir / "linker-wrapper"),
    }
    with (
        api.step.nest("build"),
        api.macos_sdk(),
        api.context(
            cwd=src_dir,
            env_prefixes={"PATH": [cipd_dir / "bin"]},
            env=additional_env,
        ),
    ):
        target_platform = api.platform_util.host
        sysroot = get_sysroot(api, cipd_dir, target_platform)

        # Prepare all the wrapper scripts
        with api.step.nest("set up wrapper scripts"):
            # pairs of executable
            wrapped_executables = [
                ("cc-wrapper", cipd_dir.joinpath("bin", "clang")),
                ("cxx-wrapper", cipd_dir.joinpath("bin", "clang++")),
                ("asm-wrapper", cipd_dir.joinpath("bin", "clang")),
            ]

            for pair in wrapped_executables:
                (name, binary) = pair
                path = tmp_dir / name
                api.file.write_text(
                    f"write wrapper {name}",
                    path,
                    f'#!/bin/bash\nexec {binary} --sysroot={sysroot} "$@"',
                )
                api.file.chmod(f"make {name} executable", path, "0755")

            linker_wrapper_path = tmp_dir / "linker-wrapper"
            clang_binary = cipd_dir.joinpath("bin", "clang")
            api.file.write_text(
                "write wrapper linker-wrapper",
                linker_wrapper_path,
                f'#!/bin/bash\nexec {clang_binary} --sysroot={sysroot} "$@"',
            )
            api.file.chmod(
                "make linker-wrapper executable", linker_wrapper_path, "0755"
            )

        if api.platform.is_linux:
            with api.step.nest("linux-specific linker/cargo config setup"):
                # generate linker script
                linker_script_path = tmp_dir / "linker-script"
                linker = cipd_dir.joinpath("bin", "clang++")
                sysroot = cipd_dir / "sysroot"
                api.file.write_text(
                    "write linker script",
                    linker_script_path,
                    f'#!/bin/bash\nexec {linker} --sysroot={sysroot} -static-libstdc++ "$@"',
                )
                api.file.chmod(
                    "make linker script executable", linker_script_path, "0755"
                )

                # generate config.toml to specify linker script with sysroot
                cargo_config_dir = api.path.start_dir / ".cargo"
                api.file.ensure_directory("ensure .cargo directory", cargo_config_dir)
                cargo_config_path = cargo_config_dir / "config.toml"
                api.file.write_text(
                    "write cargo config.toml",
                    cargo_config_path,
                    f'[target.{host_triple}]\nlinker = "{linker_script_path}"',
                )

        cargo_args = [
            "cargo",
            "build",
            "--release",
            "--verbose",
            "--bin",
            props.bin_name,
        ]
        if props.features:
            cargo_args += ["--features", ",".join(props.features)]

        with api.context(env=dict(props.env)):
            api.step("cargo build", cargo_args)

        api.file.ensure_directory("ensure the install directory exists", install_dir)
        api.file.move(
            "move binary to install directory",
            src_dir.joinpath("target/release/" + props.bin_name),
            install_dir / props.bin_name,
        )

    if props.dry_run:
        api.cas_util.upload(install_dir, output_property="isolated")
    else:
        api.cipd_util.upload_package(
            props.cipd_package,
            install_dir,
            search_tag={"git_revision": revision},
        )


def get_sysroot(
    api: DEPS, cipd_dir: config_types.Path, platform: Platform
) -> config_types.Path:
    if platform.is_linux:
        return cipd_dir / "sysroot"
    if platform.is_mac:
        return api.macos_sdk.sysroot
    raise api.step.StepFailure("unsupported platform")  # pragma: no cover


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    test_remote = (
        "https://fuchsia.googlesource.com/third_party/github.com/rust-lang/rust-bindgen"
    )
    test_bin = "bindgen"
    test_cipd = "fuchsia/third_party/rust_bindgen/${platform}"
    yield (
        api.test("ci")
        + api.platform.name("linux")
        + api.properties(
            InputProperties(
                remote=test_remote,
                bin_name=test_bin,
                cipd_package=test_cipd,
                dry_run=True,
            )
        )
    )
    yield (
        api.test("prod")
        + api.platform.name("mac")
        + api.properties(
            InputProperties(
                remote=test_remote,
                bin_name=test_bin,
                cipd_package=test_cipd,
                dry_run=False,
                features=["bogus-feature-for-testing", "second-fake-feature"],
                env={"CFG_RELEASE": "true"},
            )
        )
    )
