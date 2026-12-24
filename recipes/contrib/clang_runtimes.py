# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Clang toolchain without any runtimes."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest
from PB.recipes.fuchsia.contrib.clang_runtimes import InputProperties

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git_checkout as git_checkout_module,
    ninja as ninja_module,
    raw_result as raw_result_module,
    toolchain as toolchain_module,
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
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    cmake: cmake_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    ninja: ninja_module.API
    path: path_module.API
    platform: platform_module.API
    proto: proto_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    toolchain: toolchain_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"

# TODO(https://fxbug.dev/327507421): Remove this temporary SDK version pin when
# we have a concrete solution.
FUCHSIA_SDK_VERSION = "f18"

FUCHSIA_MULTILIBS = [
    "compat",
    "asan",
    "noexcept",
    "asan+noexcept",
    "hwasan",
    "hwasan+noexcept",
]

FUCHSIA_MULTILIBS_TARGET = {
    "compat": [
        "x86_64-unknown-fuchsia",
        "aarch64-unknown-fuchsia",
        "riscv64-unknown-fuchsia",
    ],
    "asan": [
        "x86_64-unknown-fuchsia",
        "aarch64-unknown-fuchsia",
        "riscv64-unknown-fuchsia",
    ],
    "noexcept": [
        "x86_64-unknown-fuchsia",
        "aarch64-unknown-fuchsia",
        "riscv64-unknown-fuchsia",
    ],
    "asan+noexcept": [
        "x86_64-unknown-fuchsia",
        "aarch64-unknown-fuchsia",
        "riscv64-unknown-fuchsia",
    ],
    "hwasan": ["aarch64-unknown-fuchsia", "riscv64-unknown-fuchsia"],
    "hwasan+noexcept": ["aarch64-unknown-fuchsia", "riscv64-unknown-fuchsia"],
}


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    # default values
    if not props.remote:
        props.remote = "https://llvm.googlesource.com/llvm-project"
    if not props.revision:
        props.revision = "refs/heads/main"
    ninja_jobs = api.platform.cpu_count
    host_platform = api.cipd_util.platform_name
    target_platform = props.platform or host_platform

    manifest = Manifest()
    staging_dir = api.path.start_dir

    cipd_dir = ensure_llvm_deps_prebuilts(
        api,
        manifest=manifest,
    )

    llvm_dir, revision = api.git_checkout(props.remote, fallback_ref=props.revision)
    git_checkout = manifest.directories[str(llvm_dir)].git_checkout
    git_checkout.repo_url = props.remote
    git_checkout.revision = revision
    env_prefixes = {"PATH": [cipd_dir.joinpath("bin")]}
    target_triple = api.toolchain.PLATFORM_TO_TRIPLE[target_platform]
    host_triple = api.toolchain.PLATFORM_TO_TRIPLE[host_platform]
    linux_sysroot = cipd_dir.joinpath("linux")
    linux_riscv_sysroot = cipd_dir.joinpath("focal")

    version_data = api.file.read_text(
        name="Read LLVM version",
        source=llvm_dir.joinpath("cmake", "Modules", "LLVMVersion.cmake"),
        test_data="""# The LLVM Version number information

if(NOT DEFINED LLVM_VERSION_MAJOR)
  set(LLVM_VERSION_MAJOR 19)
endif()
if(NOT DEFINED LLVM_VERSION_MINOR)
  set(LLVM_VERSION_MINOR 0)
endif()
if(NOT DEFINED LLVM_VERSION_PATCH)
  set(LLVM_VERSION_PATCH 0)
endif()
if(NOT DEFINED LLVM_VERSION_SUFFIX)
  set(LLVM_VERSION_SUFFIX git)
endif()""",
    )
    package_version = parse_llvm_version(version_data)

    toolchain_dir = staging_dir.joinpath("llvm_build")
    api.file.ensure_directory("create llvm build dir", toolchain_dir)
    pkg_dir = staging_dir.joinpath("llvm_install")
    if props.cas_digest:
        api.cas_util.download(
            props.cas_digest,
            toolchain_dir,
        )
    api.file.ensure_directory("create pkg dir", pkg_dir)

    with api.step.nest("update sdk"):
        fuchsia_sdk_dir = api.path.start_dir / "sdk"
        api.file.copytree("copy sdk", cipd_dir / "sdk", fuchsia_sdk_dir)
        api.file.chmod(
            "chmod pkg/sysroot/meta.json",
            fuchsia_sdk_dir.joinpath("pkg", "sysroot", "meta.json"),
            "0644",
        )

    with api.context(env_prefixes=env_prefixes):
        arguments: dict[str, Any] = {
            "target_triple": target_triple,
            "host_triple": host_triple,
            "target_sysroot": linux_sysroot,
            "host_sysroot": linux_sysroot,
            "linux_sysroot": linux_sysroot,
            "llvm_repo": props.remote,
            "ninja": api.ninja.path,
            "cflags": "",
            "cxxflags": "",
            "ldflags": "",
            "package_version": package_version,
            "toolchain_dir": toolchain_dir,
            "install_prefix": "",
            "lto_option": "False",
        }
        arguments.update(
            api.toolchain.toolchain_base_args(api.platform.name, toolchain_dir)
        )
        options = api.toolchain.toolchain_base_flags(api.platform.name)
        options.extend(api.toolchain.toolchain_repo_flags())
        options.extend(api.toolchain.toolchain_lto_flags())

        api.file.write_proto(
            "source manifest",
            pkg_dir.joinpath("source_manifest.json"),
            manifest,
            api.proto.JSONPB,
        )

        options.extend(
            [
                f"-DPython3_EXECUTABLE={api.toolchain.python3_path}",
            ]
        )

        # build builtin + runtimes
        options.extend(
            [
                "-DCMAKE_C_COMPILER_WORKS=ON",
                "-DCMAKE_CXX_COMPILER_WORKS=ON",
                "-DCMAKE_ASM_COMPILER_WORKS=ON",
                "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
                "-DCMAKE_EXPORT_COMPILE_COMMANDS=1",
                "-DPACKAGE_VERSION={package_version}",
                "-DLLVM_BINARY_DIR={toolchain_dir}/bin",
                "-DLLVM_CONFIG_PATH={config}",
                "-DLLVM_ENABLE_WERROR=OFF",
                "-DLLVM_HOST_TRIPLE={host_triple}",
                "-DLLVM_HAVE_LINK_VERSION_SCRIPT=1",
                "-DLLVM_USE_RELATIVE_PATHS_IN_DEBUG_INFO=OFF",
                "-DLLVM_USE_RELATIVE_PATHS_IN_FILES=ON",
                "-DLLVM_SOURCE_PREFIX=",
                "-DLLVM_ENABLE_PER_TARGET_RUNTIME_DIR=ON",
                "-DCOMPILER_RT_DEFAULT_TARGET_ONLY=ON",
                "-DHAVE_LLVM_LIT=ON",
                "-DCLANG_RESOURCE_DIR=",
                "-DCMAKE_C_COMPILER_TARGET={target_triple}",
                "-DCMAKE_CXX_COMPILER_TARGET={target_triple}",
                "-DCMAKE_ASM_COMPILER_TARGET={target_triple}",
                "-DLLVM_DEFAULT_TARGET_TRIPLE={target_triple}",
                "-DCMAKE_ASM_FLAGS={cflags}",
                "-DCMAKE_CXX_FLAGS={cxxflags}",
                "-DCMAKE_C_FLAGS={cflags}",
                "-DCMAKE_EXE_LINKER_FLAG={ldflags}",
                "-DCMAKE_MODULE_LINKER_FLAGS={ldflags}",
                "-DCMAKE_SHARED_LINKER_FLAGS={ldflags}",
                "-DCMAKE_SYSTEM_NAME={target_platform}",
            ]
        )
        arguments["ldflags"] = "-fuse-ld=lld"
        env = {
            "CLANG_MODULE_CACHE_PATH": "",
        }

        with api.step.nest("build runtimes"):
            for runtime_triple in props.targets:
                extra_options = []
                arguments["target_triple"] = runtime_triple
                runtime_arch, runtime_platform = parse_triple(runtime_triple)
                arch = runtime_arch
                if arch in ("x86_64", "i386"):
                    arch = "x64"
                elif arch == "aarch64":
                    arch = "arm64"
                compiler_flags = f"--target={runtime_triple} "
                linker_flags = "-fuse-ld=lld"
                if runtime_platform == "linux":
                    if runtime_arch == "riscv64":
                        arguments["target_sysroot"] = linux_riscv_sysroot
                    else:
                        arguments["target_sysroot"] = linux_sysroot
                elif runtime_platform == "fuchsia":
                    extra_options.append("-DCOMPILER_RT_BUILD_STANDALONE_LIBATOMIC=ON")
                    arguments["target_sysroot"] = fuchsia_sdk_dir.joinpath(
                        "arch", arch, "sysroot"
                    )
                    compiler_flags += f"-I{fuchsia_sdk_dir.joinpath('pkg', 'sync', 'include')} -I{fuchsia_sdk_dir.joinpath('pkg', 'fdio', 'include')}"
                    linker_flags = f"-L{fuchsia_sdk_dir.joinpath('arch', arch, 'lib')}"
                elif runtime_platform in ("elf", "eabi"):
                    runtime_platform = "generic"
                    arguments["target_sysroot"] = ""
                    extra_options.append("-DCOMPILER_RT_BAREMETAL_BUILD=ON")
                if runtime_triple == "armv6m-unknown-eabi":
                    compiler_flags = (
                        "--target=armv6m-unknown-eabi -mcpu=cortex-m0plus -mthumb"
                    )
                    extra_options.append("-DCMAKE_SYSTEM_PROCESSOR=arm")
                elif runtime_triple == "riscv32-unknown-elf":
                    compiler_flags = "--target=riscv32-unknown-elf -march=rv32imc_zicsr_zifencei -mabi=ilp32 -Wno-atomic-alignment -D_LIBCPP_PRINT=1"
                    extra_options.append("-DCMAKE_SYSTEM_PROCESSOR=RISCV")

                arguments.update(
                    {
                        "target_triple": runtime_triple,
                        "target_platform": runtime_platform[0].upper()
                        + runtime_platform[1:],
                        "cflags": compiler_flags,
                        "cxxflags": compiler_flags,
                        "ldflags": linker_flags,
                    }
                )

                triple_install_dir = pkg_dir / runtime_triple
                build_builtins(
                    api=api,
                    runtime_triple=runtime_triple,
                    toolchain_dir=toolchain_dir,
                    llvm_dir=llvm_dir,
                    options=options + extra_options,
                    arguments=arguments,
                    ninja_jobs=ninja_jobs,
                    env=env,
                    install_dir=triple_install_dir,
                )

                if runtime_arch == "i386" and runtime_platform == "fuchsia":
                    # Skip i386 Fuchsia runtime build.
                    continue

                build_runtimes(
                    api=api,
                    runtime_triple=runtime_triple,
                    toolchain_dir=toolchain_dir,
                    llvm_dir=llvm_dir,
                    options=options + extra_options,
                    arguments=arguments,
                    ninja_jobs=ninja_jobs,
                    env=env,
                    runtime_platform=runtime_platform,
                    install_dir=triple_install_dir,
                )

                if props.enable_fuchsia_multilib:
                    for multilib in FUCHSIA_MULTILIBS:
                        if runtime_triple in FUCHSIA_MULTILIBS_TARGET[multilib]:
                            build_runtimes(
                                api=api,
                                runtime_triple=runtime_triple,
                                toolchain_dir=toolchain_dir,
                                llvm_dir=llvm_dir,
                                options=options,
                                arguments=arguments,
                                ninja_jobs=ninja_jobs,
                                env=env,
                                runtime_platform=runtime_platform,
                                multilib=multilib,
                                install_dir=triple_install_dir,
                            )
                api.cas_util.upload(triple_install_dir, output_property=runtime_triple)
                if props.upload_package:
                    # The published package has the same name for every platform.
                    api.cipd_util.upload_package(
                        f"fuchsia/third_party/clang/target/{runtime_triple}",
                        triple_install_dir,
                        search_tag={"git_revision": revision},
                        repository=props.remote,
                    )


def build_builtins(
    api: DEPS,
    runtime_triple: str,
    toolchain_dir: config_types.Path,
    llvm_dir: config_types.Path,
    options: list[str],
    arguments: Mapping[str, Any],
    ninja_jobs: int,
    env: Mapping[str, Any],
    install_dir: config_types.Path,
) -> None:
    with api.step.nest(f"builtins-{runtime_triple}"), api.context(env=env):
        builtins_options = options[:]
        builtins_options.extend(
            [
                f"-DLLVM_LIBRARY_OUTPUT_INTDIR={toolchain_dir.joinpath('.', 'lib')}",
                f"-DLLVM_RUNTIME_OUTPUT_INTDIR={toolchain_dir.joinpath('.', 'bin')}",
            ]
        )
        builtins_build_dir = toolchain_dir.joinpath(
            "runtimes", f"builtins-{runtime_triple}"
        )
        api.cmake(
            step_name="configure",
            src_dir=llvm_dir.joinpath("compiler-rt", "lib", "builtins"),
            build_dir=builtins_build_dir,
            extra_args=[option.format(**arguments) for option in builtins_options],
        )
        api.file.read_text(
            "read CMakeConfigureLog.yaml",
            builtins_build_dir.joinpath("CMakeFiles", "CMakeConfigureLog.yaml"),
        )
        api.ninja(
            "build",
            ninja_jobs=ninja_jobs,
            build_dir=builtins_build_dir,
        )
        env_install = dict(env)
        env_install["DESTDIR"] = install_dir
        with api.context(env=env_install):
            api.ninja(
                "install",
                ninja_args=["install"],
                build_dir=builtins_build_dir,
                ninja_jobs=ninja_jobs,
            )


def build_runtimes(
    api: DEPS,
    runtime_triple: str,
    toolchain_dir: config_types.Path,
    llvm_dir: config_types.Path,
    options: list[str],
    arguments: dict[str, Any],
    ninja_jobs: int,
    env: Mapping[str, Any],
    runtime_platform: str,
    install_dir: config_types.Path,
    multilib: str | None = None,
) -> None:
    runtime_triple_with_sufix = runtime_triple
    if multilib:
        runtime_triple_with_sufix += f"+{multilib}"
    runtime_string = f"runtimes-{runtime_triple_with_sufix}"
    with api.step.nest(runtime_string), api.context(env=env):
        runtimes_options = options[:]
        runtimes_options.extend(
            [
                "-DLLVM_ENABLE_PROJECTS_USED=ON",
                f"-DLLVM_RUNTIMES_TARGET={runtime_triple}",
                "-DCOMPILER_RT_BUILD_BUILTINS=OFF",
                "-DLLVM_LIBC_FULL_BUILD=ON",
                "-DLLVM_USE_LINKER=lld",
                "-DLLVM_ENABLE_ASSERTIONS=OFF",
                f"-DLLVM_TOOLS_DIR={toolchain_dir.joinpath('bin')}",
                "-DLIBCXX_ENABLE_SHARED=OFF",
                "-DLIBCXX_USE_COMPILER_RT=ON",
            ]
        )

        if runtime_platform == "generic":
            runtimes_options.extend(
                [
                    "-DLLVM_ENABLE_RUNTIMES=libc;libcxx",
                    "-DLLVM_INCLUDE_TESTS=OFF",
                    "-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY",
                    "-DLIBC_ENABLE_USE_BY_CLANG=ON",
                    "-DLIBCXX_ENABLE_STATIC=ON",
                    "-DLIBCXX_SHARED_OUTPUT_NAME=c++-shared",
                    "-DLIBCXX_CXX_ABI=none",
                    "-DLIBCXX_ENABLE_FILESYSTEM=OFF",
                    "-DLIBCXX_ENABLE_RANDOM_DEVICE=OFF",
                    "-DLIBCXX_ENABLE_LOCALIZATION=OFF",
                    "-DLIBCXX_ENABLE_UNICODE=OFF",
                    "-DLIBCXX_ENABLE_WIDE_CHARACTERS=OFF",
                    "-DLIBCXX_ENABLE_EXCEPTIONS=OFF",
                    "-DLIBCXX_ENABLE_RTTI=OFF",
                    "-DLIBCXX_ENABLE_THREADS=OFF",
                    "-DLIBCXX_ENABLE_MONOTONIC_CLOCK=OFF",
                    "-DRUNTIMES_USE_LIBC=llvm-libc",
                ]
            )
        else:
            runtimes_options.extend(
                [
                    "-DLLVM_ENABLE_RUNTIMES=compiler-rt;libcxx;libcxxabi;libunwind",
                    "-DLLVM_INCLUDE_TESTS=ON",
                    "-DCOMPILER_RT_CXX_LIBRARY=libcxx",
                    "-DCOMPILER_RT_USE_BUILTINS_LIBRARY=ON",
                    "-DCOMPILER_RT_USE_LLVM_UNWINDER=ON",
                    "-DLIBCXXABI_USE_COMPILER_RT=ON",
                    "-DLIBCXXABI_USE_LLVM_UNWINDER=ON",
                    "-DLIBCXX_ABI_VERSION=2",
                    "-DLIBCXX_ENABLE_STATIC_ABI_LIBRARY=ON",
                    "-DLIBUNWIND_USE_COMPILER_RT=ON",
                    "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                    "-DCOMPILER_RT_USE_ATOMIC_LIBRARY=ON",
                ]
            )

        if runtime_platform == "linux":
            runtimes_options.extend(
                [
                    "-DCOMPILER_RT_CAN_EXECUTE_TESTS=ON",
                    "-DLIBCXXABI_ENABLE_SHARED=OFF",
                    "-DLIBCXXABI_INSTALL_LIBRARY=OFF",
                    "-DLIBUNWIND_ENABLE_SHARED=OFF",
                    "-DSANITIZER_CXX_ABI=libc++",
                    "-DSANITIZER_CXX_ABI_INTREE=ON",
                    "-DSANITIZER_TEST_CXX=libc++",
                    "-DSANITIZER_TEST_CXX_INTREE=ON",
                ]
            )

        if runtime_platform == "fuchsia":
            runtimes_options.extend(
                [
                    "-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON",
                    "-DLIBCXXABI_HERMETIC_STATIC_LIBRARY=ON",
                    "-DLIBCXXABI_INSTALL_STATIC_LIBRARY=OFF",
                    "-DLIBCXX_HERMETIC_STATIC_LIBRARY=ON",
                    "-DLIBCXX_STATICALLY_LINK_ABI_IN_SHARED_LIBRARY=OFF",
                    "-DLIBUNWIND_HIDE_SYMBOLS=ON",
                ]
            )
            if multilib:
                runtimes_options.extend(
                    [
                        f"-DLLVM_RUNTIMES_PREFIX={runtime_triple}/",
                        f"-DLLVM_RUNTIMES_LIBDIR_SUBDIR={multilib}",
                        "-DLLVM_BUILD_COMPILER_RT=OFF",
                    ]
                )
                if "asan" in multilib or "hwasan" in multilib:
                    runtimes_options.extend(
                        [
                            (
                                "-DLLVM_USE_SANITIZER=" + "Address"
                                if "asan" in multilib
                                else "HWAddress"
                            ),
                            "-DLIBCXXABI_ENABLE_NEW_DELETE_DEFINITIONS=OFF",
                            "-DLIBCXX_ENABLE_NEW_DELETE_DEFINITIONS=OFF",
                        ]
                    )
                if "noexcept" in multilib or "compat" in multilib:
                    runtimes_options.extend(
                        [
                            "-DLIBCXXABI_ENABLE_EXCEPTIONS=OFF",
                            "-DLIBCXX_ENABLE_EXCEPTIONS=OFF",
                        ]
                    )
                if "compat" in multilib:
                    arguments["cxxflags"] += " -fc++-abi=itanium"
        runtimes_build_dir = toolchain_dir.joinpath("runtimes", runtime_string)
        api.cmake(
            step_name="configure",
            src_dir=llvm_dir.joinpath("runtimes"),
            build_dir=runtimes_build_dir,
            extra_args=[option.format(**arguments) for option in runtimes_options],
        )
        api.file.read_text(
            "read CMakeConfigureLog.yaml",
            runtimes_build_dir.joinpath("CMakeFiles", "CMakeConfigureLog.yaml"),
        )
        api.ninja(
            "build",
            ninja_jobs=ninja_jobs,
            build_dir=runtimes_build_dir,
        )
        env_install = dict(env)
        env_install["DESTDIR"] = install_dir
        with api.context(env=env_install):
            api.ninja(
                "install",
                ninja_args=["install"],
                build_dir=runtimes_build_dir,
                ninja_jobs=ninja_jobs,
            )


def ensure_llvm_deps_prebuilts(
    api: DEPS,
    manifest: Manifest,
    fetch_integration_toolchain: bool = True,
) -> config_types.Path:
    with api.step.nest("ensure packages"):
        cipd_dir = api.path.start_dir.joinpath("cipd")
        pkgs = api.cipd.EnsureFile()
        # Use Linux x64 SDK on all platforms. We only need the sysroot, we
        # don't use any tools so the host architecture is irrelevant.
        pkgs.add_package("fuchsia/sdk/core/linux-amd64", FUCHSIA_SDK_VERSION, "sdk")
        if fetch_integration_toolchain:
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

        ensured = api.cipd.ensure(cipd_dir, pkgs)
        for subdir, pins in ensured.items():
            directory = manifest.directories[str(cipd_dir.joinpath(subdir))]
            directory.cipd_server_host = CIPD_SERVER_HOST
            for pin in pins:
                directory.cipd_package[pin.package].instance_id = pin.instance_id
        return cipd_dir


def parse_llvm_version(version_data: str) -> str:
    lines = version_data.splitlines()
    major = "0"
    minor = "0"
    patch = "0"
    suffix = "git"
    keywords = {
        "major": "set(LLVM_VERSION_MAJOR",
        "minor": "set(LLVM_VERSION_MINOR",
        "patch": "set(LLVM_VERSION_PATCH",
        "suffix": "set(LLVM_VERSION_SUFFIX",
    }

    def parse_value(data: str, keyword: str) -> str:
        return data[data.index(keyword) + len(keyword) : data.index(")")].strip()

    for line in lines:
        if keywords["major"] in line:
            major = parse_value(line, keywords["major"])
        elif keywords["minor"] in line:
            minor = parse_value(line, keywords["minor"])
        elif keywords["patch"] in line:
            patch = parse_value(line, keywords["patch"])
        elif keywords["suffix"] in line:
            suffix = parse_value(line, keywords["suffix"])
    return f"{major}.{minor}.{patch}{suffix}"


def parse_triple(triple: str) -> tuple[str, str]:
    items = triple.split("-")
    arch = items[0]
    if items[1] == "unknown" or items[1] == "apple" or items[1] == "pc":
        platform = items[2]
    else:
        platform = items[1]
    return (arch, platform)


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
        + api.properties(
            InputProperties(
                targets=[
                    "aarch64-unknown-linux-gnu",
                    "armv7-unknown-linux-gnueabihf",
                    "i386-unknown-linux-gnu",
                    "riscv64-unknown-linux-gnu",
                    "x86_64-unknown-linux-gnu",
                    "i386-unknown-fuchsia",
                    "x86_64-fuchsia",
                    "riscv64-unknown-fuchsia",
                    "aarch64-unknown-fuchsia",
                    "armv6m-unknown-eabi",
                    "riscv32-unknown-elf",
                ],
                cas_digest="a" * 40,
                enable_fuchsia_multilib=True,
                upload_package=True,
            )
        )
    )
