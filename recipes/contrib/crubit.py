# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building Crubit C++/Rust interop tools."""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.crubit import InputProperties

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git as git_module,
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
    git: git_module.API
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
        props.remote = (
            "https://fuchsia.googlesource.com/third_party/github.com/google/crubit"
        )
    if not props.revision:
        props.revision = "refs/heads/main"
    if not props.llvm_remote:
        props.llvm_remote = "https://llvm.googlesource.com/llvm-project"
    if not props.llvm_version:
        props.llvm_version = "integration"

    ninja_jobs = api.platform.cpu_count

    host_platform = api.platform_util.host
    if not (host_platform.is_linux or host_platform.is_mac):  # pragma: no cover
        raise api.step.StepFailure("Only Linux and macOS are supported")

    if bool(props.rust_revision) != bool(props.llvm_revision):
        raise api.step.StepFailure(
            "rust_revision and llvm_revision must be set together"
        )
    if props.rust_cas_digest and not props.rust_revision:
        raise api.step.StepFailure(
            "rust_revision and llvm_revision must be set when rust_cas_digest is set"
        )
    if props.rust_revision and props.rust_version:
        raise api.step.StepFailure(
            "rust_version must not be set together with rust_revision"
        )

    if props.rust_revision:
        rust_revision = props.rust_revision
        llvm_revision = props.llvm_revision
    else:
        rust_version = props.rust_version or "integration"
        rust_pkg = f"fuchsia/third_party/rust/host/{host_platform.platform}"
        instance = api.cipd.describe(
            rust_pkg,
            rust_version,
            test_data_tags=[f"git_revisions:{'a' * 40},{'b' * 40}"],
        )
        for tag in instance.tags:
            if tag.tag.startswith("git_revisions:"):
                rust_revision, llvm_revision = tag.tag.removeprefix(
                    "git_revisions:"
                ).split(",", 2)
                break
        else:
            raise api.step.StepFailure(
                f"No git_revisions tag found on {rust_pkg}@{rust_version}"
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
        rust_cas_digest=props.rust_cas_digest,
        rust_cas_instance=props.rust_cas_instance,
    )

    llvm_dir, _llvm_rev = api.git_checkout(
        props.llvm_remote, revision=llvm_revision, step_name="checkout llvm"
    )
    with api.context(cwd=llvm_dir):
        llvm_timestamp = api.git.get_timestamp(step_name="get llvm commit timestamp")
    llvm_dev_date = datetime.datetime.fromtimestamp(
        int(llvm_timestamp), datetime.UTC
    ).strftime("%Y%m%d")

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
        absl_install_dir = host_dep_libs.absl.build(host_platform.triple)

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
        llvm_env = {
            "CLANG_MODULE_CACHE_PATH": "",
        }

        # FIXME(http://b/42159023): Our llvm build does include the clang libraries to cipd,
        # which is blocked on https://github.com/llvm/llvm-project/pull/198720. We can remove this
        # once we get that working.
        with api.step.nest("clang"), api.context(env=llvm_env):
            api.cmake(
                step_name="configure",
                src_dir=llvm_dir / "llvm",
                build_dir=llvm_build_dir,
                extra_args=[option.format(**arguments) for option in options],
            )
            api.ninja(
                "build",
                ["llvm-libraries", "clang-libraries"],
                ninja_jobs=ninja_jobs,
                build_dir=llvm_build_dir,
            )

        install_dir = staging_dir / "install"
        api.file.ensure_directory("ensure install directory", install_dir)
        api.file.ensure_directory("ensure bin directory", install_dir / "bin")

        rustflags = [
            f"-Clinker={cipd_dir / 'bin' / 'clang++'}",
            f"-Clink-arg=--sysroot={host_sysroot}",
            "-Cdefault-linker-libraries=yes",
            f"-L{cipd_dir / 'lib'}",
            f"-L{zlib_install_dir / 'lib'}",
            f"-L{zstd_install_dir / 'lib'}",
        ]

        cflags = [
            f"--sysroot={host_sysroot}",
        ]

        cxxflags = [
            f"--sysroot={host_sysroot}",
            f"-DCRUBIT_LLVM_DEV_DATE={llvm_dev_date}",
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
                    "-Clink-arg=-framework",
                    "-Clink-arg=CoreFoundation",
                ]
            )

        clang_include_paths = [
            llvm_dir / "clang" / "include",
            llvm_dir / "llvm" / "include",
            llvm_build_dir / "tools" / "clang" / "include",
            llvm_build_dir / "include",
        ]

        cargo_env = {
            "ABSL_INCLUDE_PATH": str(absl_install_dir / "include"),
            "ABSL_LIB_STATIC_PATH": str(absl_install_dir / "lib"),
            "AR": str(cipd_dir / "bin" / "llvm-ar"),
            "CARGO_ENCODED_RUSTFLAGS": "\x1f".join(rustflags),
            "CC": str(cipd_dir / "bin" / "clang"),
            "CFLAGS": " ".join(cflags),
            "CLANG_INCLUDE_PATH": ",".join(str(p) for p in clang_include_paths),
            "CLANG_LIB_STATIC_PATH": str(llvm_build_dir / "lib"),
            "CXX": str(cipd_dir / "bin" / "clang++"),
            "CXXFLAGS": " ".join(cxxflags),
            "RANLIB": str(cipd_dir / "bin" / "llvm-ranlib"),
            "RUSTC": str(cipd_dir / "bin" / "rustc"),
        }

        binaries = ["cc_bindings_from_rs", "rs_bindings_from_cc"]
        cargo_args = [
            cipd_dir / "bin" / "cargo",
            "build",
            "--release",
            "--verbose",
            "--locked",
            "--bin",
            "cc_bindings_from_rs",
            "--bin",
            "rs_bindings_from_cc",
        ]

        with api.context(cwd=crubit_dir, env=cargo_env):
            api.step("cargo build", cargo_args)

        for bin_name in binaries:
            api.file.copy(
                f"copy {bin_name} to install directory",
                crubit_dir / "target" / "release" / bin_name,
                install_dir / "bin" / bin_name,
            )
            api.step(
                f"strip {bin_name}",
                [
                    cipd_dir / "bin" / "llvm-strip",
                    install_dir / "bin" / bin_name,
                ],
            )

        api.file.copytree(
            "copy support directory to install directory",
            crubit_dir / "support",
            install_dir / "support",
        )
        api.file.copy(
            "copy LICENSE to install directory",
            crubit_dir / "LICENSE",
            install_dir / "LICENSE",
        )

    if props.dry_run:
        api.cas_util.upload(install_dir, output_property="isolated")
    else:
        revisions = f"{crubit_revision},{rust_revision},{llvm_revision}"
        api.cipd_util.upload_package(
            props.cipd_package,
            install_dir,
            search_tag={"git_revisions": revisions},
            # Lets the toolchain roller find the Crubit packages built against
            # a given Rust toolchain.
            tags={"rust_revisions": f"{rust_revision},{llvm_revision}"},
        )


def ensure_prebuilts(
    api: DEPS,
    host_triple: str,
    rust_version: str,
    llvm_version: str,
    rust_cas_digest: str = "",
    rust_cas_instance: str = "",
) -> config_types.Path:
    with api.context(infra_steps=True):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/clang/${platform}", llvm_version)
        if not rust_cas_digest:
            pkgs.add_package("fuchsia/third_party/rust/host/${platform}", rust_version)
            pkgs.add_package("fuchsia/third_party/rustc-dev/${platform}", rust_version)
            pkgs.add_package(
                f"fuchsia/third_party/rust/target/{host_triple}", rust_version
            )
        if api.platform.is_linux:
            pkgs.add_package(
                "fuchsia/third_party/sysroot/linux", "integration", "linux"
            )
        api.cipd.ensure(cipd_dir, pkgs)
        if rust_cas_digest:
            api.cas_util.download(
                digest=rust_cas_digest,
                output_dir=cipd_dir,
                step_name="download rust toolchain from cas",
                cas_instance=rust_cas_instance or None,
            )

        return cipd_dir


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    test_cipd = "fuchsia/third_party/crubit/${platform}"
    test_cas_digest = (
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855/0"
    )
    rust_cipd_version = f"git_revisions:{'a' * 40},{'b' * 40}"

    def rust_from_cipd(version: str) -> recipe_test_api.TestData:
        return api.post_process(
            post_process.StepCommandContains,
            "ensure_installed",
            [
                "-ensure-file",
                f"fuchsia/third_party/clang/${{platform}} integration\n"
                f"fuchsia/third_party/rust/host/${{platform}} {version}\n"
                f"fuchsia/third_party/rustc-dev/${{platform}} {version}\n"
                f"fuchsia/third_party/rust/target/x86_64-unknown-linux-gnu {version}\n"
                "@Subdir linux\n"
                "fuchsia/third_party/sysroot/linux integration",
            ],
        )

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
        api.test("ci_linux_x64_cas_rust")
        + api.platform.name("linux")
        + api.properties(
            InputProperties(
                cipd_package=test_cipd,
                dry_run=True,
                rust_cas_digest=test_cas_digest,
                rust_cas_instance="projects/example/instances/default_instance",
                rust_revision="a" * 40,
                llvm_revision="b" * 40,
            )
        )
        + api.post_process(
            post_process.StepCommandContains,
            "download rust toolchain from cas",
            ["-digest", test_cas_digest],
        )
        + api.post_process(
            post_process.DoesNotRun,
            "cipd describe fuchsia/third_party/rust/host/linux-amd64",
        )
        # Only Clang and the sysroot are fetched from CIPD.
        + api.post_process(
            post_process.StepCommandContains,
            "ensure_installed",
            [
                "-ensure-file",
                "fuchsia/third_party/clang/${platform} integration\n"
                "@Subdir linux\n"
                "fuchsia/third_party/sysroot/linux integration",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("ci_linux_x64_cas_rust_missing_revisions", status="FAILURE")
        + api.platform.name("linux")
        + api.properties(
            InputProperties(
                cipd_package=test_cipd,
                dry_run=True,
                rust_cas_digest=test_cas_digest,
            )
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            "rust_revision and llvm_revision must be set when rust_cas_digest is set",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("missing_llvm_revision", status="FAILURE")
        + api.platform.name("linux")
        + api.properties(
            InputProperties(
                cipd_package=test_cipd,
                rust_revision="a" * 40,
            )
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            "rust_revision and llvm_revision must be set together",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("rust_version_and_revision", status="FAILURE")
        + api.platform.name("linux")
        + api.properties(
            InputProperties(
                cipd_package=test_cipd,
                rust_version="latest",
                rust_revision="a" * 40,
                llvm_revision="b" * 40,
            )
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            "rust_version must not be set together with rust_revision",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("prod_linux_x64")
        + api.platform.name("linux")
        + api.properties(
            InputProperties(
                cipd_package=test_cipd,
                dry_run=False,
                rust_revision="a" * 40,
                llvm_revision="b" * 40,
            )
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"cipd.register {test_cipd}",
            ["-tag", f"rust_revisions:{'a' * 40},{'b' * 40}"],
        )
        # The Rust toolchain is fetched from CIPD at the given revisions.
        + api.post_process(
            post_process.DoesNotRun,
            "cipd describe fuchsia/third_party/rust/host/linux-amd64",
        )
        + rust_from_cipd(rust_cipd_version)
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
