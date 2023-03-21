# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building LLVM."""

import contextlib
import re

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/cas_util",
    "fuchsia/cipd_util",
    "fuchsia/cmake",
    "fuchsia/git_checkout",
    "fuchsia/goma",
    "fuchsia/macos_sdk",
    "fuchsia/ninja",
    "fuchsia/platform_util",
    "fuchsia/rbe",
    "fuchsia/status_check",
    "fuchsia/zlib",
    "fuchsia/zstd",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

ARCH_TO_TARGET = {
    "x86_64": "x64",
    "aarch64": "arm64",
}

PLATFORM_TO_TRIPLE = {
    "linux-amd64": ["x86_64-linux-gnu"],
    "linux-arm64": ["aarch64-linux-gnu"],
    "mac-amd64": ["x86_64-apple-darwin"],
    "fuchsia": ["x86_64-fuchsia", "aarch64-fuchsia"],
}
PLATFORMS = PLATFORM_TO_TRIPLE.keys()

LLVM_PROJECT_GIT = "https://llvm.googlesource.com/llvm-project"

# The components to build & distribute. This contains all the dependencies of zxdb, i.e.
# LLVMAArch64Disassembler, LLVMX86Disassembler, LLVMDebugInfoDWARF and their recursive dependencies.
DEFAULT_COMPONENTS = [
    "llvm-headers",
    "LLVMAArch64Desc",
    "LLVMAArch64Disassembler",
    "LLVMAArch64Info",
    "LLVMAArch64Utils",
    "LLVMAsmParser",
    "LLVMBinaryFormat",
    "LLVMBitReader",
    "LLVMBitstreamReader",
    "LLVMCore",
    "LLVMDebugInfoCodeView",
    "LLVMDebugInfoMSF",
    "LLVMDebugInfoDWARF",
    "LLVMDebugInfoPDB",
    "LLVMDemangle",
    "LLVMIRReader",
    "LLVMMC",
    "LLVMMCDisassembler",
    "LLVMMCParser",
    "LLVMObject",
    "LLVMProfileData",
    "LLVMRemarks",
    "LLVMSupport",
    "LLVMSymbolize",
    "LLVMTargetParser",
    "LLVMTextAPI",
    "LLVMX86Desc",
    "LLVMX86Disassembler",
    "LLVMX86Info",
]

PROPERTIES = {
    "repository": Property(
        kind=str, help="Git repository URL", default=LLVM_PROJECT_GIT
    ),
    "revision": Property(kind=str, help="Revision", default=None),
    "platform": Property(kind=str, help="CIPD platform for the target", default=None),
    "version": Property(
        kind=str,
        help="CIPD version of the toolchain package",
        default="integration",
    ),
    "components": Property(
        kind=list,
        help="LLVM components to distribute",
        default=DEFAULT_COMPONENTS,
    ),
    "use_rbe": Property(
        kind=bool,
        help="Use reclient for remote C++ builds (takes precedence over Goma)",
        default=False,
    ),
}


def RunSteps(api, repository, revision, platform, version, components, use_rbe):
    use_goma = (
        not api.platform.arch == "arm" and api.platform.bits == 64
    ) and not api.platform.is_win

    if use_rbe:
        ninja_jobs = api.goma.jobs  # doesn't really use Goma
        remote_build_context = api.rbe(
            absolute_path_policy=api.rbe.AbsolutePathPolicy.ALLOW
        )
    elif use_goma:
        ninja_jobs = api.goma.jobs
        remote_build_context = api.goma()
    else:
        ninja_jobs = api.platform.cpu_count
        remote_build_context = contextlib.nullcontext()

    host_platform = api.cipd_util.platform_name
    platform = platform or host_platform

    with api.step.nest("ensure_packages"):
        with api.context(infra_steps=True):
            cipd_dir = api.path["start_dir"].join("cipd")
            # TODO: deduplicate this and the clang toolchain recipe
            pkgs = api.cipd.EnsureFile()
            pkgs.add_package("fuchsia/third_party/clang/${platform}", version)
            if platform.startswith("linux"):
                pkgs.add_package(
                    "fuchsia/third_party/sysroot/linux",
                    "integration",
                    "sysroot",
                )
            if platform.startswith("fuchsia"):
                pkgs.add_package("fuchsia/sdk/core/${platform}", "latest", "sdk")
            api.cipd.ensure(cipd_dir, pkgs)

    staging_dir = api.path["start_dir"].join("staging")
    pkg_dir = staging_dir.join("root")
    api.file.ensure_directory("create pkg root dir", pkg_dir)

    llvm_dir, revision = api.git_checkout(repository)

    # build llvm
    with api.macos_sdk(), remote_build_context:
        targets = PLATFORM_TO_TRIPLE[platform]
        for triple in targets:
            build_dir = staging_dir.join(f"llvm_{triple.replace('-', '_')}_build_dir")
            api.file.ensure_directory(f"create {triple} llvm build dir", build_dir)

            if len(targets) > 1:
                install_dir = staging_dir.join(
                    f"llvm_{triple.replace('-', '_')}_install_dir"
                )
                api.file.ensure_directory(
                    f"create {triple} llvm install dir", install_dir
                )
            else:
                install_dir = pkg_dir

            target = ARCH_TO_TARGET[triple.split("-")[0]]
            if platform == "fuchsia":
                sysroot = cipd_dir.join("sdk", "arch", target, "sysroot")
            elif platform.startswith("linux"):
                sysroot = cipd_dir.join("sysroot")
            elif platform.startswith("mac"):
                # TODO(fxbug.dev/3043): Eventually use our own hermetic sysroot.
                step_result = api.step(
                    "xcrun",
                    ["xcrun", "--sdk", "macosx", "--show-sdk-path"],
                    stdout=api.raw_io.output_text(name="sdk-path", add_output_log=True),
                    step_test_data=lambda: api.raw_io.test_api.stream_output_text(
                        "/some/xcode/path"
                    ),
                )
                sysroot = step_result.stdout.strip()

            # Shared build options between mac and linux builders.
            extra_options = [
                f"-DCMAKE_MAKE_PROGRAM={api.ninja.path}",
                "-DCMAKE_INSTALL_PREFIX=",
                f"-DCMAKE_SYSROOT={sysroot}",
                f"-DCMAKE_C_COMPILER={cipd_dir.join('bin', 'clang')}",
                f"-DCMAKE_C_COMPILER_TARGET={triple}",
                f"-DCMAKE_CXX_COMPILER={cipd_dir.join('bin', 'clang++')}",
                f"-DCMAKE_CXX_COMPILER_TARGET={triple}",
                f"-DCMAKE_ASM_COMPILER={cipd_dir.join('bin', 'clang')}",
                f"-DCMAKE_ASM_COMPILER_TARGET={triple}",
            ]

            if not platform.startswith("mac"):
                extra_options += [
                    f"-DCMAKE_AR={cipd_dir.join('bin', 'llvm-ar')}",
                    f"-DCMAKE_LINKER={cipd_dir.join('bin', 'ld.lld')}",
                    f"-DCMAKE_NM={cipd_dir.join('bin', 'llvm-nm')}",
                    f"-DCMAKE_OBJCOPY={cipd_dir.join('bin', 'llvm-objcopy')}",
                    f"-DCMAKE_OBJDUMP={cipd_dir.join('bin', 'llvm-objdump')}",
                    f"-DCMAKE_RANLIB={cipd_dir.join('bin', 'llvm-ranlib')}",
                    f"-DCMAKE_STRIP={cipd_dir.join('bin', 'llvm-strip')}",
                ]
            else:
                extra_options += [
                    f"-DCMAKE_DSYMUTIL={cipd_dir.join('bin', 'dsymutil')}",
                ]

            # TODO: deduplicate these flags with clang_toolchain recipe.
            if platform.startswith("linux"):
                llvm_linker_flags = [
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-static-libstdc++ -ldl -lpthread"
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            elif platform.startswith("mac"):
                llvm_linker_flags = [
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-nostdlib++ {cipd_dir.join('lib', 'libc++.a')}"
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            elif platform == "fuchsia":
                llvm_linker_flags = [
                    "-DCROSS_TOOLCHAIN_FLAGS_NATIVE="
                    + "-DCMAKE_SHARED_LINKER_FLAGS=-ldl -lpthread;"
                    + "-DCMAKE_MODULE_LINKER_FLAGS=-ldl -lpthread;"
                    + "-DCMAKE_EXE_LINKER_FLAGS=-ldl -lpthread;"
                    + "-DCMAKE_POLICY_DEFAULT_CMP0056=NEW"
                ]

            if platform != host_platform:
                system = platform.split("-")[0].replace("mac", "darwin").capitalize()
                extra_options.append(f"-DCMAKE_SYSTEM_NAME={system}")

            compiler_launcher = None
            if use_rbe:
                compiler_launcher = api.rbe.cxx_compiler_wrapper()
            elif use_goma:
                compiler_launcher = api.goma.goma_dir.join("gomacc")

            if compiler_launcher:
                extra_options.extend(
                    [
                        f"-DCMAKE_C_COMPILER_LAUNCHER={compiler_launcher}",
                        f"-DCMAKE_CXX_COMPILER_LAUNCHER={compiler_launcher}",
                        f"-DCMAKE_ASM_COMPILER_LAUNCHER={compiler_launcher}",
                    ]
                )

            # We only need a host build.
            with api.step.nest("zlib"):
                zlib_install_dir_host = api.zlib.build(
                    args=extra_options
                    + [
                        # TODO: once we no longer build libLTO, we can drop
                        # this.
                        "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                    ],
                    platform=api.platform_util.platform(host_platform),
                )
                use_zlib_options = [
                    f"-DZLIB_INCLUDE_DIR={zlib_install_dir_host.join('include')}",
                    f"-DZLIB_LIBRARY={zlib_install_dir_host.join('lib', 'zlibstatic.lib' if api.platform.is_win else 'libz.a')}",
                ]

            # We only need a host build.
            with api.step.nest("zstd"):
                zstd_install_dir_host = api.zstd.build(
                    args=extra_options
                    + [
                        "-DZSTD_BUILD_SHARED=OFF",
                        # TODO: once we no longer build libLTO, we can drop
                        # this.
                        "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                    ],
                    ninja_jobs=ninja_jobs,
                )
                use_zstd_options = [
                    f"-Dzstd_INCLUDE_DIR={zstd_install_dir_host.join('include')}",
                    f"-Dzstd_LIBRARY={zstd_install_dir_host.join('lib', 'libzstd.a')}",
                ]

            # TODO(jruthe): Enable -DLLVM_ENABLE_ZSTD=ON when fxbug.dev/123467 is complete.
            api.cmake(
                src_dir=llvm_dir.join("llvm"),
                build_dir=build_dir,
                extra_args=[
                    "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
                    f"-DLLVM_HOST_TRIPLE={triple}",
                    "-DLLVM_TARGETS_TO_BUILD=X86;AArch64",
                    "-DLLVM_DISTRIBUTION_COMPONENTS=" + ";".join(components),
                    "-DLLVM_BUILD_LLVM_DYLIB=ON",
                    "-DLLVM_EXTERNALIZE_DEBUGINFO=ON",
                    "-DLLVM_ENABLE_LIBXML2=OFF",
                    "-DLLVM_ENABLE_TERMINFO=OFF",
                    "-DLLVM_ENABLE_ZLIB=ON",
                    "-DLLVM_ENABLE_ZSTD=ON",
                    "-DLLVM_ENABLE_BACKTRACES=OFF",
                    "-DLLVM_ENABLE_LLD=ON",
                ]
                + llvm_linker_flags
                + extra_options
                + use_zlib_options
                + use_zstd_options,
                step_name=f"configure {triple} llvm",
            )
            api.ninja(
                f"build {triple} llvm",
                ["distribution"],
                build_dir=build_dir,
                ninja_jobs=ninja_jobs,
            )

            with api.context(env={"DESTDIR": install_dir}):
                api.ninja(
                    f"install {triple} llvm",
                    ["install-distribution"],
                    build_dir=build_dir,
                )

            if platform == "fuchsia":
                api.file.copytree(
                    f"copy {triple} libs",
                    install_dir.join("lib"),
                    pkg_dir.join("arch", target, "lib"),
                )

        if platform == "fuchsia":
            api.step(
                "merge headers",
                cmd=[
                    "python3",
                    api.resource("merge_headers.py"),
                    "--out",
                    pkg_dir.join("pkg", "llvm", "include"),
                    "--def1",
                    "__aarch64__",
                    "--def2",
                    "__x86_64__",
                    staging_dir.join("llvm_x86_64_fuchsia_install_dir", "include"),
                    staging_dir.join("llvm_aarch64_fuchsia_install_dir", "include"),
                ],
            )

    if platform == "fuchsia":
        include_dir = pkg_dir.join("pkg", "llvm", "include")
    else:
        include_dir = pkg_dir.join("include")
    step_result = api.file.read_text(
        "llvm-config.h",
        include_dir.join("llvm", "Config", "llvm-config.h"),
        test_data='#define LLVM_VERSION_STRING "7.0.0svn"',
    )
    m = re.search(r'LLVM_VERSION_STRING "([a-zA-Z0-9.-]+)"', step_result)
    assert m, "Cannot determine LLVM version"
    llvm_version = m.group(1)

    api.file.copy("copy license file", llvm_dir.join("llvm", "LICENSE.TXT"), pkg_dir)

    api.cas_util.upload(pkg_dir)

    api.cipd_util.upload_package(
        f"fuchsia/third_party/llvm/{platform}",
        pkg_dir,
        search_tag={"git_revision": revision},
        repository=repository,
        metadata=[("version", llvm_version)],
    )


def GenTests(api):
    revision = "75b05681239cb309a23fcb4f8864f177e5aa62da"
    for platform in PLATFORMS:
        yield (
            api.status_check.test(platform.replace("-", "_"))
            + api.buildbucket.ci_build(git_repo=LLVM_PROJECT_GIT, revision=revision)
            + api.properties(platform=platform)
            + api.step_data(
                "checkout.git rev-parse", api.raw_io.stream_output_text(revision)
            )
        )

    yield (
        api.status_check.test("linux_arm64_rbe")
        + api.buildbucket.ci_build(git_repo=LLVM_PROJECT_GIT, revision=revision)
        + api.properties(platform="linux-arm64", use_rbe=True)
        + api.step_data(
            "checkout.git rev-parse", api.raw_io.stream_output_text(revision)
        )
    )
    yield (
        api.status_check.test("linux_arm64_host")
        + api.buildbucket.ci_build(git_repo=LLVM_PROJECT_GIT, revision=revision)
        + api.platform.name("linux")
        + api.platform.arch("arm")
        + api.platform.bits(64)
        + api.properties(platform="linux-arm64")
        + api.step_data(
            "checkout.git rev-parse", api.raw_io.stream_output_text(revision)
        )
    )
