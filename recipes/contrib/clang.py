# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Clang toolchain without any runtimes."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest
from PB.recipes.fuchsia.contrib.clang import InputProperties

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cmake as cmake_module,
    git_checkout as git_checkout_module,
    go as go_module,
    macos_sdk as macos_sdk_module,
    ninja as ninja_module,
    platform_util as platform_util_module,
    raw_result as raw_result_module,
    rbe as rbe_module,
    resultdb_util as resultdb_util_module,
    tensorflow as tensorflow_module,
    toolchain as toolchain_module,
    toolchain_3p_libs as toolchain_3p_libs_module,
    windows_sdk as windows_sdk_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    proto as proto_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cmake: cmake_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    go: go_module.API
    macos_sdk: macos_sdk_module.API
    ninja: ninja_module.API
    path: path_module.API
    platform: platform_module.API
    platform_util: platform_util_module.API
    proto: proto_module.API
    raw_result: raw_result_module.API
    rbe: rbe_module.API
    resultdb_util: resultdb_util_module.API
    step: step_module.API
    tensorflow: tensorflow_module.API
    toolchain: toolchain_module.API
    toolchain_3p_libs: toolchain_3p_libs_module.API
    windows_sdk: windows_sdk_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"
GIT_VERSION = "version:2@2.35.1.chromium.8"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    # default values
    if not props.remote:
        props.remote = "https://llvm.googlesource.com/llvm-project"
    if not props.revision:
        props.revision = "refs/heads/main"
    use_rbe = api.rbe.is_supported
    if use_rbe:
        ninja_jobs = api.rbe.jobs
        remote_build_context = api.rbe(
            absolute_path_policy=api.rbe.AbsolutePathPolicy.ALLOW
        )
    else:
        ninja_jobs = api.platform.cpu_count
        remote_build_context = contextlib.nullcontext()
    host_platform = api.platform_util.host
    target_platform = (
        api.platform_util.platform(props.platform) if props.platform else host_platform
    )

    use_breakpad = host_platform.is_linux and host_platform.arch == "amd64"
    enable_ml_inliner = target_platform.platform not in ("linux-arm64", "mac-arm64")
    manifest = Manifest()
    staging_dir = api.path.start_dir
    pkg_dir = staging_dir.joinpath("llvm_install")
    api.file.ensure_directory("create pkg dir", pkg_dir)

    cipd_dir = ensure_llvm_deps_prebuilts(
        api,
        target_platform.platform,
        use_breakpad=use_breakpad,
        enable_ml_inliner=enable_ml_inliner,
        manifest=manifest,
    )
    llvm_dir, revision = api.git_checkout(
        props.remote, fallback_ref=props.revision, max_fetch_jobs=8
    )
    git_checkout = manifest.directories[str(llvm_dir)].git_checkout
    git_checkout.repo_url = props.remote
    git_checkout.revision = revision
    env_prefixes = {"PATH": [cipd_dir.joinpath("usr", "bin"), cipd_dir.joinpath("bin")]}
    target_triple = target_platform.triple
    host_triple = host_platform.triple
    linux_sysroot = cipd_dir.joinpath("linux")

    with (
        remote_build_context,
        api.context(env_prefixes=env_prefixes),
        api.windows_sdk(),
        api.macos_sdk(kind="ios"),
    ):
        arguments = {
            "target_triple": target_triple,
            "host_triple": host_triple,
            "linux_sysroot": linux_sysroot,
            "llvm_repo": props.remote,
            "lto_option": "False",
            "ninja": api.ninja.path,
            "install_prefix": "",
        }
        if host_platform.is_win:
            arguments["host_sysroot"] = api.windows_sdk.sdk_dir
        elif host_platform.is_linux:
            arguments["host_sysroot"] = linux_sysroot
        elif host_platform.is_mac:
            arguments["host_sysroot"] = api.macos_sdk.sysroot
        if target_platform.is_win:
            arguments["target_sysroot"] = api.windows_sdk.sdk_dir
        elif target_platform.is_linux:
            arguments["target_sysroot"] = linux_sysroot
        elif target_platform.is_mac:
            arguments["target_sysroot"] = api.macos_sdk.sysroot
        arguments.update(api.toolchain.toolchain_base_args(api.platform.name, cipd_dir))
        options = api.toolchain.toolchain_base_flags(api.platform.name)
        options.extend(api.toolchain.toolchain_repo_flags())
        options.extend(api.toolchain.toolchain_lto_flags())

        arguments.update({"cflags": "", "cxxflags": "", "ldflags": ""})
        api.file.write_proto(
            "source manifest",
            pkg_dir.joinpath("source_manifest.json"),
            manifest,
            api.proto.JSONPB,
        )
        # build clang+llvm
        build_dir = staging_dir.joinpath("llvm_build")
        api.file.ensure_directory("create llvm build dir", build_dir)
        options.extend(
            [
                f"-DPython3_EXECUTABLE={api.toolchain.python3_path}",
            ]
        )
        if api.platform.is_mac:
            options.extend(
                [
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-nostdlib++ {cipd_dir.joinpath('lib', 'libc++.a')}"
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            )
        else:
            options.extend(
                [
                    # Unprefixed flags are used by the first stage compiler.
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-static-libstdc++"
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            )
        env = {
            "CLANG_MODULE_CACHE_PATH": "",
        }

        compiler_wrapper = None
        if use_rbe:
            compiler_wrapper = api.rbe.cxx_compiler_wrapper()
            arguments["compiler_wrapper"] = compiler_wrapper
            options.extend(api.toolchain.compiler_wrapper_flags())

        with api.step.nest("build llvm dependencies"):
            options.append("-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON")
            host_dep_libs = api.toolchain_3p_libs(
                toolchain_dir=cipd_dir,
                sysroot_dir=arguments["host_sysroot"],
                manifest=manifest,
                compiler_wrapper=compiler_wrapper,
            )

            zlib_install_dir = host_dep_libs.zlib.build(host_triple)
            options.extend(
                api.toolchain.zlib_deps_flags(zlib_install_dir, api.platform.is_win)
            )

            zstd_install_dir = host_dep_libs.zstd.build(host_triple)
            options.extend(api.toolchain.zstd_deps_flags(zstd_install_dir))

            libxml2_install_dir = host_dep_libs.libxml2.build(host_triple)
            options.extend(api.toolchain.libxml2_deps_flags(libxml2_install_dir))

            boringssl_install_dir = host_dep_libs.boringssl.build(
                host_triple,
                cmake_extra_args=[
                    "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                    f"-DGO_EXECUTABLE={api.go.go_root.joinpath('bin', 'go')}",
                ],
            )
            options.extend(api.toolchain.openssl_deps_flags(boringssl_install_dir))

            curl_install_dir = host_dep_libs.curl.build(
                host_triple,
                ssl_install_dir=boringssl_install_dir,
                zlib_install_dir=zlib_install_dir,
            )
            options.extend(api.toolchain.curl_deps_flags(curl_install_dir))

            cpp_httplib_install_dir = host_dep_libs.cpp_httplib.build(
                host_triple, zlib_install_dir=zlib_install_dir
            )
            options.extend(api.toolchain.httplib_deps_flags(cpp_httplib_install_dir))

            opencsd_install_dir = host_dep_libs.opencsd.build(
                host_triple,
            )
            options.extend(api.toolchain.opencsd_deps_flags(opencsd_install_dir))

        if enable_ml_inliner:
            tensorflow_path = (
                api.tensorflow.path
                if target_platform.is_win
                else cipd_dir / "model" / "tensorflow"
            )
            options.extend(
                api.toolchain.toolchain_ml_inliner_flags(
                    cipd_dir.joinpath("model"), tensorflow_path
                )
            )
            options.append("-DCMAKE_POLICY_VERSION_MINIMUM=3.5")

        options.extend(api.toolchain.toolchain_assertion_flags(props))

        options.extend(
            api.toolchain.toolchain_lit_flags(
                api.resultdb_util.resultdb_filename,
                jobs=32
                if api.platform.is_mac and api.platform.cpu_count > 32
                else None,
            )
        )

        with api.step.nest("clang"), api.context(env=env):
            api.cmake(
                step_name="configure",
                src_dir=llvm_dir.joinpath("llvm"),
                build_dir=build_dir,
                extra_args=[option.format(**arguments) for option in options]
                + ["-C", api.resource("Fuchsia-toolchain.cmake")],
            )
            api.file.read_text(
                "read CMakeConfigureLog.yaml",
                build_dir.joinpath("CMakeFiles", "CMakeConfigureLog.yaml"),
            )
            # Build the toolchain distribution.
            api.ninja(
                "build",
                ["toolchain-distribution"],
                ninja_jobs=ninja_jobs,
                build_dir=build_dir,
            )
            # Pack the toolchain distribution
            with api.context(env={"DESTDIR": pkg_dir}):
                api.ninja(
                    "install",
                    ["install-toolchain-distribution"],
                    ninja_jobs=ninja_jobs,
                    build_dir=build_dir,
                )
            cas_digest = api.cas_util.upload(pkg_dir, output_property="isolated")
            filter_out_regexps = []
            if api.platform.is_win:
                filter_out_regexps.extend(
                    [
                        # TODO(fxbug.dev/573624275): Temporarily disable extract_symbols tests that
                        # deadlock on Windows bots with >63 logical processors.
                        "LLVM :: tools/extract_symbols/registry-itanium.test",
                        "LLVM :: tools/extract_symbols/registry-microsoft.test",
                    ]
                )
            filter_str = "|".join(filter_out_regexps)
            env = (
                {
                    "LIT_FILTER_OUT": filter_str,
                }
                if filter_str
                else {}
            )
            with api.context(env=env), api.resultdb_util.upload_to_resultdb(build_dir):
                api.ninja(
                    "tests",
                    [
                        "-k0",
                        "check-clang",
                        "check-llvm",
                        "check-lld",
                    ],
                    ninja_jobs=ninja_jobs,
                    build_dir=build_dir,
                )
        bucket = api.buildbucket.build.builder.bucket
        if bucket.endswith(".shadow"):
            bucket = bucket[: -len(".shadow")]
        if (
            props.runtime_builders
            and target_platform.platform in props.runtime_builders
        ):
            api.toolchain.trigger_toolchain_build(
                toolchain_name="clang_runtimes",
                gitiles_repository=props.remote,
                gitiles_revision=revision,
                properties={
                    "cas_digest": cas_digest,
                    "targets": [
                        # TODO(haowei): move this into builder config.
                        "riscv32-unknown-elf",
                    ],
                },
                bucket=bucket,
                builders=props.runtime_builders[target_platform.platform],
            )


def ensure_llvm_deps_prebuilts(
    api: DEPS,
    target_platform_cipd: str,
    use_breakpad: bool = False,
    enable_ml_inliner: bool = False,
    manifest: Manifest | None = None,
) -> config_types.Path:
    with api.step.nest("ensure packages"):
        cipd_dir = api.path.start_dir.joinpath("cipd")
        pkgs = api.cipd.EnsureFile()
        # Use Linux x64 SDK on all platforms. We only need the sysroot, we
        # don't use any tools so the host architecture is irrelevant.
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
        pkgs.add_package(
            "fuchsia/third_party/sysroot/linux",
            "integration",
            "linux",
        )
        pkgs.add_package(
            "fuchsia/third_party/sysroot/focal",
            "git_revision:fa7a5a9710540f30ff98ae48b62f2cdf72ed2acd",
            "focal",
        )
        if enable_ml_inliner:
            pkgs.add_package(
                f"fuchsia/model/inlining/{target_platform_cipd}",
                "git_revision:0ee1ce61a844b8fd285ff1a2c47c4b8690fd2b7d",
                "model",
            )
        if use_breakpad:
            pkgs.add_package(
                "fuchsia/tools/breakpad/${platform}", "integration", "breakpad"
            )
        if api.platform.is_win:
            # Clang tests rely on POSIX tools provided by 'git for windows'
            # package and they need to be in PATH.
            pkgs.add_package("infra/3pp/tools/git/${platform}", GIT_VERSION)

        ensured = api.cipd.ensure(cipd_dir, pkgs)
        for subdir, pins in ensured.items():
            directory = manifest.directories[str(cipd_dir.joinpath(subdir))]
            directory.cipd_server_host = CIPD_SERVER_HOST
            for pin in pins:
                directory.cipd_package[pin.package].instance_id = pin.instance_id
        return cipd_dir


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("ci_linux_x64")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.properties(runtime_builders={"linux-amd64": ["clang-runtimes-linux-x64"]})
    )
    yield (
        api.test("ci_shadow_linux_x64")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci.shadow",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.properties(runtime_builders={"linux-amd64": ["clang-runtimes-linux-x64"]})
    )
    yield (
        api.test("ci_win_x64")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("win")
        + api.properties()
    )
    yield (
        api.test("ci_mac_x64")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("mac")
        + api.properties()
    )
