# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building LLVM."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.llvm import InputProperties

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git_checkout as git_checkout_module,
    gitiles as gitiles_module,
    linux_sdk as linux_sdk_module,
    macos_sdk as macos_sdk_module,
    ninja as ninja_module,
    platform_util as platform_util_module,
    python3 as python3_module,
    raw_result as raw_result_module,
    rbe as rbe_module,
    toolchain as toolchain_module,
    toolchain_3p_libs as toolchain_3p_libs_module,
)
from RECIPE_MODULES.fuchsia.platform_util.api import Platform
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    raw_io as raw_io_module,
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
    gitiles: gitiles_module.API
    linux_sdk: linux_sdk_module.API
    macos_sdk: macos_sdk_module.API
    ninja: ninja_module.API
    path: path_module.API
    platform: platform_module.API
    platform_util: platform_util_module.API
    python3: python3_module.API
    raw_result: raw_result_module.API
    rbe: rbe_module.API
    step: step_module.API
    toolchain: toolchain_module.API
    toolchain_3p_libs: toolchain_3p_libs_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    cipd: cipd_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


ARCH_TO_TARGET = {
    "x86_64": "x64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "arm": "arm",
}

PLATFORMS = [
    "linux-amd64",
    "linux-arm64",
    "mac-amd64",
    "mac-arm64",
    "fuchsia-amd64",
    "fuchsia-arm64",
]

LLVM_PROJECT_GIT = "https://llvm.googlesource.com/llvm-project"

# The components to build & distribute. This contains all the dependencies of zxdb and Mesa,
# i.e. LLVMAArch64Disassembler, LLVMX86Disassembler, LLVMRISCVDisassembler, LLVMDebugInfoDWARF,
# and their recursive dependencies.
DEFAULT_COMPONENTS = [
    "LLVMAArch64CodeGen",
    "LLVMAArch64Desc",
    "LLVMAArch64Disassembler",
    "LLVMAArch64Info",
    "LLVMAArch64Utils",
    "LLVMARMCodeGen",
    "LLVMARMDesc",
    "LLVMARMDisassembler",
    "LLVMARMInfo",
    "LLVMARMUtils",
    "LLVMAggressiveInstCombine",
    "LLVMAnalysis",
    "LLVMAsmParser",
    "LLVMAsmPrinter",
    "LLVMBinaryFormat",
    "LLVMBitReader",
    "LLVMBitWriter",
    "LLVMBitstreamReader",
    "LLVMCFGuard",
    "LLVMCGData",
    "LLVMCodeGen",
    "LLVMCodeGenTypes",
    "LLVMCore",
    "LLVMCoroutines",
    "LLVMDebugInfoBTF",
    "LLVMDebugInfoCodeView",
    "LLVMDebugInfoDWARF",
    "LLVMDebugInfoDWARFLowLevel",
    "LLVMDebugInfoGSYM",
    "LLVMDebugInfoMSF",
    "LLVMDebugInfoPDB",
    "LLVMDemangle",
    "LLVMExecutionEngine",
    "LLVMFrontendAtomic",
    "LLVMFrontendDirective",
    "LLVMFrontendHLSL",
    "LLVMFrontendOffloading",
    "LLVMFrontendOpenMP",
    "LLVMGlobalISel",
    "LLVMHipStdPar",
    "LLVMIRPrinter",
    "LLVMIRReader",
    "LLVMInstCombine",
    "LLVMInstrumentation",
    "LLVMLinker",
    "LLVMMC",
    "LLVMMCDisassembler",
    "LLVMMCJIT",
    "LLVMMCParser",
    "LLVMObjCARCOpts",
    "LLVMObject",
    "LLVMObjectYAML",
    "LLVMOption",
    "LLVMOrcShared",
    "LLVMOrcTargetProcess",
    "LLVMPasses",
    "LLVMProfileData",
    "LLVMRISCVCodeGen",
    "LLVMRISCVDesc",
    "LLVMRISCVDisassembler",
    "LLVMRISCVInfo",
    "LLVMRemarks",
    "LLVMRuntimeDyld",
    "LLVMSandboxIR",
    "LLVMScalarOpts",
    "LLVMSelectionDAG",
    "LLVMSupport",
    "LLVMSymbolize",
    "LLVMTarget",
    "LLVMTargetParser",
    "LLVMTextAPI",
    "LLVMTransformUtils",
    "LLVMVectorize",
    "LLVMX86CodeGen",
    "LLVMX86Desc",
    "LLVMX86Disassembler",
    "LLVMX86Info",
    "LLVMipo",
    "llvm-headers",
]

FUCHSIA_COMPONENTS_DROP_LIST = [
    "LLVMDebugInfoDWARFLowLevel",
    "LLVMCGData",
    "LLVMFrontendAtomic",
    "LLVMFrontendDirective",
    "LLVMSandboxIR",
]

PROPERTIES = InputProperties

FUCHSIA_REPO = "fuchsia.googlesource.com"
FUCHSIA_PROJECT = "fuchsia"
FUCHSIA_REF = "refs/heads/main"
FUCHSIA_CMAKE_GEN_PATH = "scripts/clang/generate_cmake_sdk.py"
FUCHSIA_TEST_RUNNER_PATH = "scripts/clang/fuchsia_test_runner.py"

LLVM_FUCHSIA_FORK_REPO = "https://fuchsia.googlesource.com/third_party/llvm-project"
LLVM_FUCHSIA_FORK_REVISION = "5891d2c6e70db348cd7fab759bc03e85939a4601"

# Bump this number whenever changing this recipe in ways that affect the
# package built without also changing any upstream revision pin.
RECIPE_SALT = ""


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    props.remote = props.remote or LLVM_PROJECT_GIT
    props.version = (
        props.version or "git_revision:61aea712077a33fc4aa2be6594f5957686be2547"
    )  # "integration"

    host_platform = api.platform_util.host
    target_platform = api.platform_util.platform(
        props.platform or host_platform.platform
    )

    components = list(DEFAULT_COMPONENTS)
    if target_platform.is_fuchsia:
        for item in FUCHSIA_COMPONENTS_DROP_LIST:
            if item in components:
                components.remove(item)
        # TODO(fxbug.dev/475389377): Pin the LLVM revision to
        # the current revision used in Fuchsia until we pushed
        # all the Fuchsia LLVM changes to the upstream.
        props.remote = LLVM_FUCHSIA_FORK_REPO
        props.revision = LLVM_FUCHSIA_FORK_REVISION

    if not props.components:
        props.components.extend(components)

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

    with api.step.nest("ensure_packages"):
        with api.context(infra_steps=True):
            cipd_dir = api.path.start_dir / "cipd"
            # TODO: deduplicate this and the clang toolchain recipe
            pkgs = api.cipd.EnsureFile()
            pkgs.add_package("fuchsia/third_party/clang/${platform}", props.version)
            if target_platform.is_fuchsia:
                pkgs.add_package("fuchsia/sdk/core/${platform}", "latest", "sdk")
            api.cipd.ensure(cipd_dir, pkgs)

    sdk_version: str | None = None
    if target_platform.is_fuchsia:
        sdk_version = get_fuchsia_sdk_version_from_cipd(
            api, "fuchsia/sdk/core/linux-amd64", "latest"
        )

    staging_dir = api.path.start_dir / "staging"
    pkg_dir = staging_dir / "root"
    api.file.ensure_directory("create pkg root dir", pkg_dir)

    llvm_dir, revision = api.git_checkout(
        props.remote,
        fallback_ref=props.revision,
        max_fetch_jobs=8,
    )

    fuchsia_test_dir: config_types.Path | None = None
    sdk_cmake_generator: config_types.Path | None = None
    fuchsia_test_runner: config_types.Path | None = None
    fuchsia_sdk_dir: config_types.Path | None = None
    if target_platform.is_fuchsia:
        # TODO(fxbug.dev/136400): Replace it with Fuchsia SDK module.
        (
            fuchsia_test_dir,
            sdk_cmake_generator,
            fuchsia_test_runner,
        ) = fetch_fuchsia_sdk_helper_scripts(api)
        fuchsia_sdk_dir = cipd_dir / "sdk"

    # build llvm
    with api.macos_sdk(), api.linux_sdk(), remote_build_context:
        target_triple = target_platform.triple
        build_dir = staging_dir / "llvm_build_dir"
        api.file.ensure_directory("create llvm build dir", build_dir)
        target_arch = ARCH_TO_TARGET[target_triple.split("-")[0]]

        def add_platform_options(platform: Platform) -> list[str]:
            if platform.is_mac:
                platform_sysroot = api.macos_sdk.sysroot
            elif platform.is_fuchsia:
                platform_sysroot = cipd_dir.joinpath(
                    "sdk", "arch", target_arch, "sysroot"
                )
                # Fuchsia uses the same settings as Linux for the build.
            elif platform.is_linux:
                platform_sysroot = api.linux_sdk.sysroot
            else:  # pragma: no cover
                assert False, "unsupported platform"

            arguments = {
                "ninja": api.ninja.path,
                "install_prefix": "",
                "target_sysroot": platform_sysroot,
            }

            # Fuchsia uses the same settings as Linux.
            platform_name = (
                "linux" if platform.is_fuchsia else platform.normalized_platform_name
            )
            arguments.update(api.toolchain.toolchain_base_args(platform_name, cipd_dir))

            options = api.toolchain.toolchain_base_flags(platform_name)

            if platform.is_mac:
                options.extend(
                    [f"-DCMAKE_DSYMUTIL={cipd_dir.joinpath('bin', 'dsymutil')}"]
                )

            options.extend(
                [
                    f"-DCMAKE_C_COMPILER_TARGET={platform.triple}",
                    f"-DCMAKE_CXX_COMPILER_TARGET={platform.triple}",
                    f"-DCMAKE_ASM_COMPILER_TARGET={platform.triple}",
                ]
            )

            if platform.is_fuchsia:
                python3_path = api.python3._python3_path
                options.extend(
                    [
                        f"-DLLVM_GTEST_RUN_UNDER={python3_path} {fuchsia_test_runner} run",
                        "-DLLVM_LIT_ARGS=-sv --no-gtest-sharding",
                    ]
                )

            if use_rbe:
                options.extend(api.toolchain.compiler_wrapper_flags())
                arguments["compiler_wrapper"] = api.rbe.cxx_compiler_wrapper()

            return [option.format(**arguments) for option in options]

        target_extra_options = add_platform_options(target_platform)

        # TODO: deduplicate these flags with clang_toolchain recipe.
        if target_platform.is_fuchsia:
            assert fuchsia_sdk_dir is not None
            assert sdk_cmake_generator is not None
            with api.step.nest("libzx"):
                libzx_build_dir = build_sdk_pkgs(
                    api,
                    pkgs=["zx"],
                    fuchsia_sdk_dir=fuchsia_sdk_dir,
                    gen_script_path=sdk_cmake_generator,
                    cmake_options=target_extra_options,
                )
            llvm_linker_flags = [
                f"-DCMAKE_C_FLAGS=-I{fuchsia_sdk_dir}/pkg/fdio/include -I{fuchsia_sdk_dir}/pkg/zx/include",
                f"-DCMAKE_CXX_FLAGS=-I{fuchsia_sdk_dir}/pkg/fdio/include -I{fuchsia_sdk_dir}/pkg/zx/include",
                f"-DCMAKE_SHARED_LINKER_FLAGS=-L{fuchsia_sdk_dir}/arch/{target_arch}/lib -L{libzx_build_dir} -ldl -lpthread -lfdio -lzircon -lzx",
                f"-DCMAKE_MODULE_LINKER_FLAGS=-L{fuchsia_sdk_dir}/arch/{target_arch}/lib -L{libzx_build_dir} -ldl -lpthread -lfdio -lzircon -lzx",
                f"-DCMAKE_EXE_LINKER_FLAGS=-L{fuchsia_sdk_dir}/arch/{target_arch}/lib -L{libzx_build_dir} -ldl -lpthread -lfdio -lzircon -lzx",
            ]
        else:
            llvm_linker_flags = api.toolchain.toolchain_host_linker_flags(
                target_platform.os,
                libcxx_a_path=cipd_dir.joinpath("lib", "libc++.a"),
                include_syslibs=True,
            )

        if host_platform.is_mac:
            host_sysroot = api.macos_sdk.sysroot
        elif host_platform.is_linux:
            host_sysroot = api.linux_sdk.sysroot
        else:  # pragma: no cover
            host_sysroot = None

        compiler_wrapper = api.rbe.cxx_compiler_wrapper() if use_rbe else None

        # We only need a host build.
        with api.step.nest("build llvm dependencies"):
            host_triple = host_platform.triple
            host_dep_libs = api.toolchain_3p_libs(
                toolchain_dir=cipd_dir,
                sysroot_dir=host_sysroot,
                compiler_wrapper=compiler_wrapper,
            )

            zlib_install_dir = host_dep_libs.zlib.build(host_triple)
            use_zlib_options = api.toolchain.zlib_deps_flags(
                zlib_install_dir, host_platform.is_win
            )

            zstd_install_dir = host_dep_libs.zstd.build(host_triple)
            use_zstd_options = api.toolchain.zstd_deps_flags(zstd_install_dir)

        llvm_extra_options = [
            "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
            "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON",
            f"-DLLVM_HOST_TRIPLE={target_platform.triple}",
            "-DLLVM_TARGETS_TO_BUILD=AArch64;RISCV;X86;ARM",
            "-DLLVM_DISTRIBUTION_COMPONENTS=" + ";".join(props.components),
            "-DLLVM_BUILD_LLVM_DYLIB=ON",
            "-DLLVM_ENABLE_PROJECTS=llvm",
            "-DLLVM_EXTERNALIZE_DEBUGINFO=ON",
            "-DLLVM_ENABLE_LIBXML2=OFF",
            "-DLLVM_ENABLE_TERMINFO=OFF",
            "-DLLVM_ENABLE_BACKTRACES=OFF",
            "-DLLVM_ENABLE_LLD=ON",
        ] + target_extra_options

        if target_platform != host_platform:
            # Doing LLVM cross compilation.
            system = target_platform.os.replace("mac", "darwin").capitalize()
            # Following options are needed for build/NATIVE step, which is responsible
            # for building host tools like TableGen during the cross compilation. If
            # these options are missing, the build bots will fail as they don't have
            # default toolchains like gcc.
            native_options = [
                "-DCMAKE_POLICY_DEFAULT_CMP0056=NEW"
            ] + api.toolchain.toolchain_native_compiler_flags(
                platform="mac" if host_platform.is_mac else "linux",
                cc_path=cipd_dir.joinpath("bin", "clang"),
                cxx_path=cipd_dir.joinpath("bin", "clang++"),
                sysroot_path=api.linux_sdk.sysroot if host_platform.is_linux else "",
                include_asm=True,
            )
            llvm_extra_options.extend(
                [
                    f"-DCMAKE_SYSTEM_NAME={system}",
                    f"-DCROSS_TOOLCHAIN_FLAGS_NATIVE={';'.join(native_options)}",
                ]
            )
            # TODO(fxbug.dev/125678): Enable ZLIB and ZSTD for Fuchsia cross
            # compilation when available.
        else:
            llvm_extra_options.extend(use_zlib_options)
            llvm_extra_options.extend(use_zstd_options)

        llvm_extra_options.extend(llvm_linker_flags)
        with api.step.nest(target_triple):
            api.cmake.build_with_ninja(
                src_dir=llvm_dir / "llvm",
                build_dir=build_dir,
                extra_args=llvm_extra_options,
                build_args=["distribution"],
                install_cmd="install-distribution",
                ninja_jobs=ninja_jobs,
                install_dir=pkg_dir,
            )

        if target_platform.is_fuchsia:
            assert fuchsia_test_dir is not None
            assert fuchsia_test_runner is not None
            assert fuchsia_sdk_dir is not None
            with fuchsia_test_context(
                api,
                fuchsia_test_dir=fuchsia_test_dir,
                runner_script=fuchsia_test_runner,
                llvm_build_dir=build_dir,
                fuchsia_sdk_dir=fuchsia_sdk_dir,
                toolchain_dir=cipd_dir,
                fuchsia_target_triple=target_triple,
            ):
                try:
                    api.ninja(
                        "run unit tests",
                        build_dir=build_dir,
                        ninja_args=["check-llvm-unit"],
                    )
                except api.step.StepFailure as e:
                    if not props.ignore_test_failure:
                        raise e

    include_dir = pkg_dir / "include"
    step_result = api.file.read_text(
        "llvm-config.h",
        include_dir.joinpath("llvm", "Config", "llvm-config.h"),
        test_data='#define LLVM_VERSION_STRING "7.0.0svn"',
    )
    m = re.search(r'LLVM_VERSION_STRING "([a-zA-Z0-9.-]+)"', step_result)
    assert m, "Cannot determine LLVM version"
    llvm_version = m.group(1)

    api.file.copy(
        "copy license file", llvm_dir.joinpath("llvm", "LICENSE.TXT"), pkg_dir
    )

    api.cas_util.upload(pkg_dir)

    if props.upload_package:
        if target_platform.is_fuchsia:
            assert sdk_version is not None
            # When building LLVM library for Fuchsia, instead of just
            # tagging the LLVM CIPD package with LLVM revision, we add
            # an additional SDK version string at the back of the LLVM
            # revision string. The version string came from the "version:nnn"
            # tag from the Fuchsia SDK CIPD package, which is corresponds to a
            # release/nnn tag in (public) fuchsia integration.git (and thus
            # is equivalent to recording the git_revision tag from the SDK
            # package, which is the commit ID for that tag). This version
            # string is technically less secure than a git commit hash or
            # CIPD instance ID because they can be changed. However, this
            # solution have better readability.
            cipd_git_repository = f"fuchsia/third_party/llvm/{target_platform.platform}"
            cipd_git_revision = f"{revision},{sdk_version}"

            # Add a bogus "salt" repository/revision to represent recipe
            # changes when the upstream revisions haven't changed.  Bump this
            # number whenever changing this recipe in ways that affect the
            # package built without also changing any upstream revision pin.
            if RECIPE_SALT:  # pragma: no cover
                cipd_git_repository += ",<salt>"
                cipd_git_revision += f",{RECIPE_SALT}"

            api.cipd_util.upload_package(
                cipd_git_repository,
                pkg_dir,
                search_tag={"git_revision": cipd_git_revision},
                repository=props.remote,
                metadata=[
                    ("version", llvm_version),
                    ("fuchsia_sdk_version", sdk_version),
                ],
            )
        else:
            api.cipd_util.upload_package(
                f"fuchsia/third_party/llvm/{target_platform.platform}",
                pkg_dir,
                search_tag={"git_revision": revision},
                repository=props.remote,
                metadata=[("version", llvm_version)],
            )


def get_fuchsia_sdk_version_from_cipd(api: DEPS, sdk_pkg: str, sdk_ref: str) -> str:
    instance = api.cipd.describe(sdk_pkg, sdk_ref)
    for entry in instance.tags:
        if entry.tag.startswith("version:"):
            return entry.tag[len("version:") :]
    raise api.step.InfraFailure("Fuchsia SDK version not found")  # pragma: no cover


@contextlib.contextmanager
def fuchsia_test_context(
    api: DEPS,
    fuchsia_test_dir: config_types.Path,
    runner_script: config_types.Path,
    llvm_build_dir: config_types.Path,
    fuchsia_sdk_dir: config_types.Path,
    toolchain_dir: config_types.Path,
    fuchsia_target_triple: str,
) -> Iterator[None]:
    with api.context(cwd=fuchsia_test_dir):
        api.python3(
            "start Fuchsia emulator",
            [
                runner_script,
                "start",
                "--build-dir",
                llvm_build_dir,
                "--sdk",
                fuchsia_sdk_dir,
                "--toolchain-dir",
                toolchain_dir,
                "--target",
                fuchsia_target_triple,
                "--local-product-bundle-path",
                fuchsia_test_dir / "local_pb",
                "--use-local-product-bundle-if-exists",
                "--verbose",
            ],
        )
    try:
        yield
    finally:
        try:
            api.file.read_text(
                "read emulator log", fuchsia_test_dir.joinpath("tmp~", "emulator_log")
            )
            api.file.read_text(
                "read emulator log",
                fuchsia_test_dir.joinpath("tmp~", "emulator_log.serial"),
            )
        except api.step.StepFailure:  # pragma: no cover
            # Ignore. Not a big deal.
            pass
        with api.context(cwd=fuchsia_test_dir):
            api.python3(
                "stop Fuchsia emulator",
                [
                    runner_script,
                    "stop",
                ],
            )


def fetch_fuchsia_sdk_helper_scripts(
    api: DEPS,
) -> tuple[config_types.Path, config_types.Path, config_types.Path]:
    fuchsia_test_dir = api.path.start_dir / "fuchsia_test"
    sdk_cmake_generator = fuchsia_test_dir / "generate_cmake_sdk.py"
    fuchsia_test_runner = fuchsia_test_dir / "fuchsia_test_runner.py"
    api.file.ensure_directory("create fuchsia test directory", fuchsia_test_dir)
    script_data = api.gitiles.fetch(
        host=FUCHSIA_REPO,
        project=FUCHSIA_PROJECT,
        path=FUCHSIA_CMAKE_GEN_PATH,
        ref=FUCHSIA_REF,
        step_name="fetch sdk cmake generator",
        test_data=b"",
    )
    api.file.write_raw(
        "write sdk cmake generator file", sdk_cmake_generator, script_data
    )
    script_data = api.gitiles.fetch(
        host=FUCHSIA_REPO,
        project=FUCHSIA_PROJECT,
        path=FUCHSIA_TEST_RUNNER_PATH,
        ref=FUCHSIA_REF,
        step_name="fetch fuchsia test runner script",
        test_data=b"",
    )
    api.file.write_raw(
        "write fuchsia test runner script", fuchsia_test_runner, script_data
    )
    return (fuchsia_test_dir, sdk_cmake_generator, fuchsia_test_runner)


def build_sdk_pkgs(
    api: DEPS,
    pkgs: Sequence[str],
    fuchsia_sdk_dir: config_types.Path,
    gen_script_path: config_types.Path,
    cmake_options: Sequence[str] = (),
) -> config_types.Path:
    sdk_build_dir = api.path.start_dir / "sdk_build"
    cmake_options = cmake_options[:]
    api.file.ensure_directory("create build dir for Fuchsia SDK", sdk_build_dir)
    cmake_output_path = fuchsia_sdk_dir / "CMakeLists.txt"
    gen_args = [
        gen_script_path,
        "--sdk-dir",
        fuchsia_sdk_dir,
        "--output",
        cmake_output_path,
    ]
    gen_args.extend(pkgs)
    api.python3(
        f"generate CMakeLists.txt for {pkgs}",
        gen_args,
    )
    api.cmake(
        src_dir=fuchsia_sdk_dir,
        build_dir=sdk_build_dir,
        extra_args=cmake_options,
    )
    api.ninja(
        "build",
        build_dir=sdk_build_dir,
    )
    return sdk_build_dir


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    revision = "75b05681239cb309a23fcb4f8864f177e5aa62da"

    def cipd_describe(package: str, version: str, tag: str) -> recipe_test_api.TestData:
        return api.step_data(
            f"cipd describe {package}",
            api.cipd.example_describe(
                package,
                version,
                test_data_tags=(tag,),
            ),
        )

    for plat in PLATFORMS:
        host_os = "mac" if plat.startswith("mac") else "linux"
        if plat.startswith("fuchsia"):
            expect_fail = "arm64" in plat
            yield (
                api.test(
                    plat.replace("-", "_"),
                    status="FAILURE" if expect_fail else "SUCCESS",
                )
                + api.platform(host_os, 64)
                + api.buildbucket.ci_build(git_repo=LLVM_PROJECT_GIT, revision=revision)
                + api.properties(
                    InputProperties(
                        platform=plat,
                        upload_package=True,
                        ignore_test_failure=not expect_fail,
                    )
                )
                + api.step_data(
                    "checkout.git rev-parse", api.raw_io.stream_output_text(revision)
                )
                + api.step_data("run unit tests", retcode=1)
                + cipd_describe(
                    package="fuchsia/sdk/core/linux-amd64",
                    version="git_revisions:" + "a" * 40,
                    tag="version:30.0",
                )
            )
        else:
            yield (
                api.test(plat.replace("-", "_"))
                + api.platform(host_os, 64)
                + api.buildbucket.ci_build(git_repo=LLVM_PROJECT_GIT, revision=revision)
                + api.properties(InputProperties(platform=plat, upload_package=True))
                + api.step_data(
                    "checkout.git rev-parse", api.raw_io.stream_output_text(revision)
                )
            )

    yield (
        api.test("linux_arm64_rbe")
        + api.buildbucket.ci_build(git_repo=LLVM_PROJECT_GIT, revision=revision)
        + api.properties(InputProperties(platform="linux-arm64"))
        + api.step_data(
            "checkout.git rev-parse", api.raw_io.stream_output_text(revision)
        )
    )
    yield (
        api.test("linux_arm64_host")
        + api.buildbucket.ci_build(git_repo=LLVM_PROJECT_GIT, revision=revision)
        + api.platform.name("linux")
        + api.platform.arch("arm")
        + api.platform.bits(64)
        + api.properties(InputProperties(platform="linux-arm64"))
        + api.step_data(
            "checkout.git rev-parse", api.raw_io.stream_output_text(revision)
        )
    )
