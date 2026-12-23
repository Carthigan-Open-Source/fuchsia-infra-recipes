# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Clang toolchain."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, cast

from google.protobuf import json_format

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest
from PB.recipes.fuchsia.contrib.clang_toolchain import InputProperties, LTOMode

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git as git_module,
    git_checkout as git_checkout_module,
    go as go_module,
    gsutil as gsutil_module,
    macos_sdk as macos_sdk_module,
    ninja as ninja_module,
    python3 as python3_module,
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
    archive as archive_module,
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    proto as proto_module,
    raw_io as raw_io_module,
    step as step_module,
)

GIT_VERSION = "version:2@2.35.1.chromium.8"


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    archive: archive_module.API
    buildbucket: buildbucket_module.API
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    cmake: cmake_module.API
    context: context_module.API
    file: file_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    go: go_module.API
    gsutil: gsutil_module.API
    macos_sdk: macos_sdk_module.API
    ninja: ninja_module.API
    path: path_module.API
    platform: platform_module.API
    proto: proto_module.API
    python3: python3_module.API
    raw_io: raw_io_module.API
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


TARGET_TO_ARCH = {
    "x64": "x86_64",
    "arm64": "aarch64",
}
TARGETS = TARGET_TO_ARCH.keys()

CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"

NINJA_LOG = ".ninja_log"

PROPERTIES = InputProperties

# TODO(fxbug.dev/442598607): Pin ninja trace to an older revision to mitigate
# issue that ninjalog feature was removed from the latest ninjatrace. Remove
# it once we have a better solution to parse ninja traces.
NINJATRACE_REVISION = "git_revision:cdfa7852faa83b43bc6f4884c7daf3439246d8c9"


@wrap_run_steps
def RunSteps(
    api: DEPS,
    props: InputProperties,
) -> None:
    # default values
    if not props.remote:
        props.remote = "https://llvm.googlesource.com/llvm-project"
    if not props.revision:
        props.revision = "refs/heads/main"
    if not props.artifact_gcs_bucket:
        props.artifact_gcs_bucket = "fuchsia-artifacts"

    use_rbe = api.rbe.is_supported
    if use_rbe:
        ninja_jobs = api.rbe.jobs
        # Valid choices for AbsolutePathPolicy for cmake-based builds are:
        #   RELATIVIZE: rewrite commands using relative paths for remote
        #     execution.
        #   ALLOW: Force the remote environment to look like local paths.
        remote_build_context = api.rbe(
            absolute_path_policy=api.rbe.AbsolutePathPolicy.ALLOW
        )
    else:
        ninja_jobs = api.platform.cpu_count
        remote_build_context = contextlib.nullcontext()

    host_platform = api.cipd_util.platform_name
    target_platform = props.platform or host_platform

    use_breakpad = host_platform == "linux-amd64"

    manifest = Manifest()
    use_ninjatrace = False

    with api.step.nest("ensure_packages"):
        with api.context(infra_steps=True):
            cipd_dir = api.path.start_dir / "cipd"
            pkgs = api.cipd.EnsureFile()
            # Use Linux x64 SDK on all platforms. We only need the sysroot, we
            # don't use any tools so the host architecture is irrelevant.
            pkgs.add_package("fuchsia/sdk/core/linux-amd64", "latest", "sdk")
            pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
            # TODO(fxbug.dev/87518) Unify cmake and ninja revisions after test failures are fixed.
            if api.platform.is_win:
                # boringssl and clang rely on POSIX tools provided in the
                # "git for windows" package, but they are not in PATH.
                # Bootstrap git again so these tools can be added to PATH.
                pkgs.add_package("infra/3pp/tools/git/${platform}", GIT_VERSION)
            win_sdk_dir: config_types.Path | None = None
            if not api.platform.is_win:
                # Experimental windows runtime cross compilation under Linux.
                win_sdk_dir = api.windows_sdk.ensure_sdk()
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
            if target_platform != "linux-riscv64":
                pkgs.add_package(
                    f"fuchsia/model/inlining/{target_platform}",
                    "git_revision:0ee1ce61a844b8fd285ff1a2c47c4b8690fd2b7d",
                    "model",
                )
            if use_breakpad:
                pkgs.add_package(
                    "fuchsia/tools/breakpad/${platform}", "integration", "breakpad"
                )
            if api.platform.arch != "arm" and not api.platform.is_win:
                use_ninjatrace = True
                pkgs.add_package(
                    "fuchsia/tools/ninjatrace/${platform}",
                    NINJATRACE_REVISION,
                    "ninjatrace",
                )
            if api.platform.is_linux:
                # TODO: Remove this once we update compiler-rt to no longer assume binutils.
                pkgs.add_package(
                    "fuchsia/third_party/binutils-gdb/${platform}",
                    "git_revision:9030a82d6f700e03ab143f0d002e9f21ae2fd52f",
                    "binutils-gdb",
                )

            ensured = api.cipd.ensure(cipd_dir, pkgs)
            for subdir, pins in ensured.items():
                directory = manifest.directories[str(cipd_dir / subdir)]
                directory.cipd_server_host = CIPD_SERVER_HOST
                for pin in pins:
                    directory.cipd_package[pin.package].instance_id = pin.instance_id

    if props.ml_inliner_cas_digest:
        with api.step.nest("Override ML Inliner model"):
            model_dir = cipd_dir / "model"
            api.file.rmtree("Remove existing ml-inliner model", model_dir)
            api.cas_util.download(
                digest=props.ml_inliner_cas_digest, output_dir=model_dir
            )

    with api.step.nest("update sdk"):
        sdk_dir = api.path.start_dir / "sdk"
        api.file.copytree("copy sdk", cipd_dir / "sdk", sdk_dir)
        api.file.chmod(
            "chmod pkg/sysroot/meta.json",
            sdk_dir.joinpath("pkg", "sysroot", "meta.json"),
            "0644",
        )

    staging_dir = api.path.start_dir
    pkg_dir = staging_dir / "llvm_install"
    api.file.ensure_directory("create pkg dir", pkg_dir)

    llvm_dir, revision = api.git_checkout(
        props.remote, fallback_ref=props.revision, max_fetch_jobs=8
    )
    git_checkout = manifest.directories[str(llvm_dir)].git_checkout
    git_checkout.repo_url = props.remote
    git_checkout.revision = revision

    with api.context(cwd=llvm_dir):
        for revert in props.reverts:
            api.git.revert(revert)

    target_triple = api.toolchain.PLATFORM_TO_TRIPLE[target_platform]
    host_triple = api.toolchain.PLATFORM_TO_TRIPLE[host_platform]
    cas_digest = ""
    clang_version = ""
    if api.platform.is_win:
        # Add git's tools to PATH.
        env_prefixes = {
            "PATH": [cipd_dir.joinpath("usr", "bin"), cipd_dir.joinpath("bin")]
        }
    else:
        env_prefixes = {"PATH": [cipd_dir / "bin"]}

    with (
        api.macos_sdk(kind="ios"),
        api.windows_sdk(),
        remote_build_context,
        api.context(env_prefixes=env_prefixes),
    ):
        if api.platform.name == "linux":
            if target_platform == "linux-riscv64":
                target_sysroot = host_sysroot = cipd_dir / "focal"
            else:
                target_sysroot = host_sysroot = cipd_dir / "linux"
        elif api.platform.name == "mac":
            # TODO(fxbug.dev/3043): Eventually use our own hermetic sysroot as for Linux.
            target_sysroot = host_sysroot = api.macos_sdk.sysroot
        elif api.platform.name == "win":
            target_sysroot = host_sysroot = api.windows_sdk.sdk_dir
        else:  # pragma: no cover
            assert False, "unsupported platform"

        arguments = {
            "target_triple": target_triple,
            "host_triple": host_triple,
            "target_sysroot": target_sysroot,
            "host_sysroot": host_sysroot,
            "linux_sysroot": cipd_dir / "linux",
            "fuchsia_sdk": sdk_dir,
            "ninja": api.ninja.path,
            "llvm_repo": props.remote,
            "install_prefix": "",
        }
        arguments.update(api.toolchain.toolchain_base_args(api.platform.name, cipd_dir))

        if use_rbe:
            compiler_wrapper = api.rbe.cxx_compiler_wrapper()
            arguments.update({"compiler_wrapper": compiler_wrapper})

        options = api.toolchain.toolchain_base_flags(api.platform.name)
        options.extend(api.toolchain.toolchain_repo_flags())

        if use_rbe:
            options.extend(api.toolchain.compiler_wrapper_flags())

        # TODO(phosek): consider moving these to a cache file
        platform_options = []
        if api.platform.is_mac:
            platform_options.extend(["-DCMAKE_OSX_DEPLOYMENT_TARGET=11.0"])
            platform_options.extend(
                [
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-nostdlib++ {cipd_dir.joinpath('lib', 'libc++.a')}"
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            )
            arguments.update(
                {
                    "cflags": "-mmacosx-version-min=11.0",
                    "cxxflags": "-mmacosx-version-min=11.0",
                    "ldflags": "-nostdlib++ "
                    + str(api.path.start_dir.joinpath("cipd", "lib", "libc++.a")),
                }
            )
        else:
            arguments.update({"cflags": "", "cxxflags": "", "ldflags": ""})

        if api.platform.is_win:
            platform_options.extend(
                [
                    "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded",
                    # The above flag was added in CMake 3.15, but some
                    # dependencies have earlier minimum versions. This policy
                    # switch applies the above flag to these as well.
                    "-DCMAKE_POLICY_DEFAULT_CMP0091=NEW",
                ]
            )
        platform_options_target = platform_options.copy()
        system_name: str | None = None
        system_processor: str | None = None
        if host_triple != target_triple:
            # TODO(phosek): Switch to api.platform_util and avoid string split.
            (os, arch) = target_platform.split("-")
            system_name = os.replace("mac", "darwin").title()
            system_processor = arch.replace("amd64", "x86_64").replace(
                "arm64", "aarch64"
            )
            toolchain_file = api.path.start_dir / "ToolChain.cmake"
            api.file.write_text(
                "write CMake toolchain file",
                toolchain_file,
                "\n".join(
                    [
                        f"set(CMAKE_SYSTEM_NAME {system_name})",
                        f"set(CMAKE_SYSTEM_PROCESSOR {system_processor})",
                        f"set(CMAKE_C_COMPILER_TARGET {target_triple})",
                        f"set(CMAKE_CXX_COMPILER_TARGET {target_triple})",
                        f"set(CMAKE_ASM_COMPILER_TARGET {target_triple})",
                        "",
                    ]
                ),
            )
            platform_options_target.append(f"-DCMAKE_TOOLCHAIN_FILE={toolchain_file}")

        with api.step.nest("build llvm dependencies"):
            options.append("-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON")
            target_dep_libs = api.toolchain_3p_libs(
                toolchain_dir=cipd_dir,
                sysroot_dir=arguments["target_sysroot"],
                manifest=manifest,
                compiler_wrapper=None
                if "compiler_wrapper" not in arguments
                else arguments["compiler_wrapper"],
            )

            zlib_install_dir_target = target_dep_libs.zlib.build(target_triple)

            zstd_install_dir = target_dep_libs.zstd.build(target_triple)

            libxml2_install_dir_target = target_dep_libs.libxml2.build(target_triple)

            boringssl_install_dir = target_dep_libs.boringssl.build(
                target_triple,
                cmake_extra_args=[
                    "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                    f"-DGO_EXECUTABLE={api.go.go_root.joinpath('bin', 'go')}",
                ],
            )

            curl_install_dir = target_dep_libs.curl.build(
                target_triple,
                ssl_install_dir=boringssl_install_dir,
                zlib_install_dir=zlib_install_dir_target,
            )

            cpp_httplib_install_dir = target_dep_libs.cpp_httplib.build(
                target_triple, zlib_install_dir=zlib_install_dir_target
            )

            opencsd_install_dir = None
            # TODO(https://fxbug.dev/599411072): Re-enable OpenCSD on Windows
            # once upstream OpenCSD fixes token pasting in
            # trc_pkt_proc_etmv3.cpp.
            if not target_platform.startswith("windows"):
                opencsd_install_dir = target_dep_libs.opencsd.build(
                    target_triple,
                )

            zlib_install_dir_host: config_types.Path | None = None
            libxml2_install_dir_host: config_types.Path | None = None
            if host_triple != target_triple:
                host_dep_libs = api.toolchain_3p_libs(
                    toolchain_dir=cipd_dir,
                    sysroot_dir=arguments["host_sysroot"],
                    manifest=manifest,
                    compiler_wrapper=None
                    if "compiler_wrapper" not in arguments
                    else arguments["compiler_wrapper"],
                )
                zlib_install_dir_host = host_dep_libs.zlib.build(host_triple)

                libxml2_install_dir_host = host_dep_libs.libxml2.build(host_triple)

        api.file.write_proto(
            "source manifest",
            pkg_dir / "source_manifest.json",
            manifest,
            api.proto.JSONPB,
        )

        # build clang+llvm
        build_dir = staging_dir / "llvm_build"
        api.file.ensure_directory("create llvm build dir", build_dir)

        arguments.update(
            {
                "BOOTSTRAP_": "",
                "STAGE2_": "STAGE2_",
                "stage2_": "stage2-",
                "_stage2": "",
            }
            if props.do_2stage
            else {"BOOTSTRAP_": "", "STAGE2_": "", "stage2_": "", "_stage2": "-stage2"}
        )

        llvm_projects = ["clang", "clang-tools-extra", "lld", "llvm", "polly"]
        llvm_runtimes = ["compiler-rt", "libcxx", "libcxxabi", "libunwind"]

        bootstrap_api = api.toolchain.with_prefix("{BOOTSTRAP_}")
        stage2_api = api.toolchain.with_prefix("{STAGE2_}")

        options.extend(
            bootstrap_api.zlib_deps_flags(
                zlib_install_dir_target,
                api.platform.is_win,
            )
        )
        options.extend(bootstrap_api.zstd_deps_flags(zstd_install_dir))
        options.extend(bootstrap_api.libxml2_deps_flags(libxml2_install_dir_target))
        options.extend(bootstrap_api.curl_deps_flags(curl_install_dir))
        options.extend(bootstrap_api.openssl_deps_flags(boringssl_install_dir))
        options.extend(bootstrap_api.httplib_deps_flags(cpp_httplib_install_dir))
        if opencsd_install_dir:
            options.extend(bootstrap_api.opencsd_deps_flags(opencsd_install_dir))
        options.append("-D{BOOTSTRAP_}CMAKE_FIND_PACKAGE_PREFER_CONFIG=ON")

        if not api.platform.is_win and host_triple == target_triple:
            assert win_sdk_dir is not None
            options.extend(
                [
                    "-DLLVM_WINSYSROOT=%s" % win_sdk_dir,
                    "-DLLVM_VFSOVERLAY=%s"
                    % win_sdk_dir.joinpath("llvm-vfsoverlay.yaml"),
                ]
            )
        options.extend(
            api.toolchain.toolchain_host_linker_flags(
                api.platform.name,
                libcxx_a_path=cipd_dir.joinpath("lib", "libc++.a"),
            )
        )
        if api.platform.is_mac and props.do_2stage:
            options.extend(
                stage2_api.toolchain_host_linker_flags(
                    "mac", build_dir.joinpath("lib", "libc++.a")
                )
            )
            options.extend(
                ["-D{STAGE2_}CMAKE_RANLIB={ranlib}"]
                + ["-D{STAGE2_}CMAKE_AR={ar}"]
                + (["-D{STAGE2_}CMAKE_LINKER={ld}"] if not props.enable_lld else [])
            )

        if host_triple != target_triple:
            assert system_name is not None
            assert system_processor is not None
            assert zlib_install_dir_host is not None
            assert libxml2_install_dir_host is not None
            arguments.update(
                {
                    "BOOTSTRAP_": "BOOTSTRAP_",
                }
            )
            options.extend(
                [
                    "-D{BOOTSTRAP_}CMAKE_SYSTEM_NAME=%s" % system_name,
                    "-D{BOOTSTRAP_}CMAKE_SYSTEM_PROCESSOR=%s" % system_processor,
                    "-D{BOOTSTRAP_}CMAKE_C_COMPILER_TARGET={target_triple}",
                    "-D{BOOTSTRAP_}CMAKE_CXX_COMPILER_TARGET={target_triple}",
                    "-D{BOOTSTRAP_}CMAKE_ASM_COMPILER_TARGET={target_triple}",
                    "-D{BOOTSTRAP_}LLVM_DEFAULT_TARGET_TRIPLE={target_triple}",
                ]
            )
            options.extend(
                api.toolchain.zlib_deps_flags(
                    zlib_install_dir_host, api.platform.is_win
                )
            )
            options.extend(api.toolchain.libxml2_deps_flags(libxml2_install_dir_host))
            options.extend(
                [
                    "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON",
                    # PGO breaks cross builds, since the cross builds abuse the 2 stage build to cross compile.
                    "-DFUCHSIA_ENABLE_PGO=OFF",
                ]
            )

        is_instrumented = False
        # Enable PGO if it is a two-stage build.
        if props.do_2stage:
            # Enable PGO on native builds.
            is_native_build = host_triple == target_triple

            # Enable PGO on native x64 Linux and arm64 Mac.
            # TODO: Re-enable Linux arm64 (https://fxbug.dev/443760766):  Re-enable on Linux arm64 once the hanging issue is resolved.
            is_supported_platform_arch = (
                api.platform.is_linux and api.platform.arch == "intel"
            ) or (api.platform.is_mac and api.platform.arch == "arm")

            if is_native_build and is_supported_platform_arch:
                is_instrumented = True
                # Add the PGO flag for the build.
                options.extend(
                    [
                        "-DFUCHSIA_ENABLE_PGO=ON",
                    ]
                )

        # STAGE2_ prefixed flags are passed to the second stage by the first stage build.

        options.extend(
            stage2_api.default_target_sysroot_flags(
                linux_sysroot="{linux_sysroot}",
                focal_sysroot=cipd_dir.joinpath("focal"),
                fuchsia_sdk="{fuchsia_sdk}",
            )
        )
        options.extend(
            stage2_api.toolchain_lit_flags(
                api.resultdb_util.resultdb_filename,
                max_single_test_time=None if api.platform.is_mac else 500,
                allow_empty_runs=True,
                jobs=60
                if api.platform.is_win and api.platform.cpu_count > 60
                else None,
            )
        )

        cross_native_flags = api.toolchain.toolchain_native_compiler_flags(
            platform=api.platform.name,
            cc_path="{cc}",
            cxx_path="{cxx}",
            sysroot_path="{host_sysroot}",
            libcxx_a_path=cipd_dir.joinpath("lib", "libc++.a")
            if api.platform.is_mac
            else None,
        )

        # TODO(fxbug.dev/127486): The stage2 build of the host tools in a cross compile doesn't
        # correctly use CMAKE_C{,XX}_COMPILER. This solution isn't ideal because it uses the
        # compiler from cipd and not the one we just built in stage1, but this is better than it
        # using a system compiler that no longer exists. See https://reviews.llvm.org/D126313#3543242.
        options.append(
            "-D{STAGE2_}CROSS_TOOLCHAIN_FLAGS_NATIVE=" + ";".join(cross_native_flags)
        )

        options.extend(
            stage2_api.toolchain_lto_flags(LTOMode.Name(props.lto_mode).title())
        )

        if props.enable_lld:
            options.append("-D{STAGE2_}LLVM_ENABLE_LLD=%s" % props.enable_lld)

        options.extend(stage2_api.toolchain_assertion_flags(props))

        if target_platform != "linux-riscv64":
            tensorflow_path = (
                api.tensorflow.path
                if target_platform.startswith("windows")
                else cipd_dir / "model" / "tensorflow"
            )
            options.extend(
                stage2_api.toolchain_ml_inliner_flags(
                    cipd_dir.joinpath("model"), tensorflow_path
                )
            )
        options.append("-D{STAGE2_}CMAKE_POLICY_VERSION_MINIMUM=3.5")

        # Directory name for storing clang reproducers during clang build
        crash_report_dir = build_dir / "clang-crashreports"
        env: dict[str, str] = {
            "CLANG_MODULE_CACHE_PATH": "",
            "CLANG_CRASH_DIAGNOSTICS_DIR": str(crash_report_dir),
        }

        options.extend(
            [
                f"-DPython3_EXECUTABLE={api.toolchain.python3_path}",
            ]
        )
        if api.platform.is_linux:
            env_prefixes = {"PATH": [cipd_dir.joinpath("binutils-gdb", "bin")]}
        else:
            env_prefixes = {}

        def maybe_run_tests(
            step_name: str,
            projects: Sequence[str],
            ninja_jobs: int | None = None,
        ) -> None:
            # TODO(fxbug.dev/353770094): Re-enable the mac-arm64 host tests once
            # the issue is solved.
            if host_platform == target_platform:
                with (
                    api.context(env=env, env_prefixes=env_prefixes),
                    api.resultdb_util.upload_to_resultdb(build_dir),
                ):
                    api.ninja(
                        step_name,
                        ["-k0"]
                        + [
                            ("{stage2_}check-" + project).format(**arguments)
                            for project in projects
                        ],
                        build_dir=build_dir,
                        ninja_jobs=ninja_jobs,
                    )

        # Upload all clang dependencies to cas.
        install_dirs = api.file.glob_paths(
            "find dependency install dirs", staging_dir, "*install*"
        )

        api.cas_util.upload(
            staging_dir,
            install_dirs,
            step_name="upload dependencies",
            output_property="deps_isolated",
        )

        with api.step.nest("clang"), api.context(env=env):
            api.cmake(
                step_name="configure",
                src_dir=llvm_dir / "llvm",
                build_dir=build_dir,
                extra_args=[option.format(**arguments) for option in options]
                + [
                    "-C",
                    llvm_dir.joinpath(
                        "clang",
                        "cmake",
                        "caches",
                        "Fuchsia{_stage2}.cmake".format(**arguments),
                    ),
                ],
            )
            api.file.read_text(
                "read CMakeConfigureLog.yaml",
                build_dir.joinpath("CMakeFiles", "CMakeConfigureLog.yaml"),
            )

            targets = ["{stage2_}toolchain-distribution".format(**arguments)]

            # If continue_after_failure is set, keep building everything that
            # doesn't depend on a failed edge, then still run the tests, and
            # re-raise the build failure at the end so that the build is
            # reported as failing on the step that failed first.
            build_failure: recipe_api.StepFailure | None = None
            try:
                # Build the full (two-stage) distribution.
                api.ninja(
                    "build",
                    (["-k0"] if props.continue_after_failure else []) + targets,
                    # This only applies to the first stage, second stage is
                    # invoked by CMake as a subprocess and will use Ninja's
                    # default.
                    ninja_jobs=ninja_jobs,
                    build_dir=build_dir,
                )
            except api.step.StepFailure as e:
                upload_crash_reproducer(
                    api,
                    crash_report_dir,
                    props.artifact_gcs_bucket,
                    str(api.buildbucket.build.id),
                )
                if not props.continue_after_failure:
                    raise e
                build_failure = e
            finally:
                upload_cmake_logs(
                    api=api,
                    build_dir=build_dir,
                )
                # Extract build traces.
                upload_build_traces(
                    api,
                    use_ninjatrace,
                    cipd_dir,
                    build_dir,
                    props.artifact_gcs_bucket,
                    str(api.buildbucket.build.id),
                )

            # Install, upload and trigger downstream builders only if the
            # build succeeded.
            bucket: str | None = None
            if build_failure is None:
                with api.context(env={"DESTDIR": str(pkg_dir)}):
                    api.ninja(
                        "install",
                        [
                            "{stage2_}install-toolchain-distribution".format(
                                **arguments
                            ),
                        ],
                        build_dir=build_dir,
                    )

                # Upload toolchain to CAS before running clang tests.
                with api.context(cwd=api.path.start_dir):
                    clang_version = api.toolchain.read_clang_version_from_build(
                        build_dir, props.do_2stage, is_instrumented
                    )
                    clang_version_major, _, _ = clang_version.split(".", 2)
                    generate_clang_runtime_json(
                        api,
                        pkg_dir,
                        cipd_dir,
                        use_breakpad,
                        clang_version_major,
                    )
                    api.toolchain.generate_license(
                        llvm_dir=llvm_dir,
                        pkg_dir=pkg_dir,
                        projects=llvm_projects + llvm_runtimes,
                        libxml2_src_dir=target_dep_libs.libxml2.src_dir,
                        zlib_src_dir=target_dep_libs.zlib.src_dir,
                        boringssl_src_dir=target_dep_libs.boringssl.src_dir,
                        is_lldb=False,
                    )
                    cas_digest = api.cas_util.upload(
                        pkg_dir, output_property="isolated"
                    )
                    # Remove shadow from bucket name if present.
                    bucket = api.buildbucket.build.builder.bucket
                    if bucket.endswith(".shadow"):
                        bucket = bucket[: -len(".shadow")]
                    if (
                        props.lldb_builders
                        and host_platform == target_platform
                        and target_platform in props.lldb_builders
                    ):
                        api.toolchain.trigger_toolchain_build(
                            toolchain_name="lldb_standalone",
                            gitiles_repository=props.remote,
                            gitiles_revision=revision,
                            properties={
                                "cas_digest": cas_digest,
                                "remote": props.remote,
                            },
                            bucket=bucket,
                            builders=props.lldb_builders[target_platform],
                            step_name="Schedule LLDB build",
                        )

            # Run the tests.
            # Note: the clang-tools-extra project uses check-clang-extra as
            # its test target.
            projects = ["clang", "lld", "llvm", "polly", "clang-extra"]
            # TODO(leonardchan): run host runtime tests for mac.
            if (
                host_triple
                in [
                    "x86_64-unknown-linux-gnu",
                    "aarch64-unknown-linux-gnu",
                    "x86_64-pc-windows-msvc",
                ]
                and not props.do_2stage
            ):
                projects += ["runtimes-" + host_triple]
            filter_out_regexps = []
            # TODO(fxbug.dev/360376573): Remove this workaround once these tests were corrected in the
            # upstream.
            if api.platform.is_win:
                filter_out_regexps.extend(
                    [
                        "libcxx/utilities/expected/expected.expected/transform_error.mandates.verify.cpp",
                        "libcxx/utilities/expected/expected.void/transform_error.mandates.verify.cpp",
                    ]
                )
            if api.platform.is_linux and api.platform.arch == "arm":
                filter_out_regexps.extend(
                    [
                        # TODO(https://issues.fuchsia.dev/405142443) Temporarily disable some msan tests
                        # as we sorted out the sysroot inconsistency issues.
                        # We might need disable them on linux-x64 builders as well when we roll them to
                        # Debian 12.
                        # Following tests failed due to the removal of sunrpc in glibc.
                        "MemorySanitizer-AARCH64 :: Linux/mallinfo2.cpp",
                        "MemorySanitizer-AARCH64 :: Linux/sunrpc.cpp",
                        "MemorySanitizer-AARCH64 :: Linux/sunrpc_bytes.cpp",
                        "MemorySanitizer-AARCH64 :: Linux/sunrpc_string.cpp",
                        "ThreadSanitizer-aarch64 :: sunrpc.cpp",
                        # TODO(https://fxbug.dev/581510136): Re-enable once the Linux sysroot is updated.
                        # Following tests failed due to the fact that libclang_rt lacks interceptors.
                        "MemorySanitizer-AARCH64 :: Linux/strlcpy_strlcat.c",
                        "MemorySanitizer-AARCH64 :: fstat.cpp",
                        "MemorySanitizer-AARCH64 :: fstat64.cpp",
                        "MemorySanitizer-AARCH64 :: fstatat64.cpp",
                        "MemorySanitizer-AARCH64 :: stat64.cpp",
                        "MemorySanitizer-Unit :: ./Msan-aarch64-Test",
                        "MemorySanitizer-Unit :: ./Msan-aarch64-with-call-Test",
                        # TODO(https://fxbug.dev/582571452): Re-enable it once the issue is resolved.
                        "ThreadSanitizer-aarch64 :: thrd_race.c",
                        # Fail because lit checks the older sysroot glibc while running on a
                        # newer host glibc.
                        "MemorySanitizer-AARCH64 :: preinit_array.cpp",
                        "ThreadSanitizer-aarch64 :: getline_nohang.cpp",
                        # Unknown
                        "SanitizerCommon-asan-aarch64-Linux :: Linux/dn_expand.cpp",
                        "SanitizerCommon-asan-aarch64-Linux :: Linux/xdrrec.cpp",
                        "SanitizerCommon-msan-aarch64-Linux :: Linux/dn_expand.cpp",
                        "SanitizerCommon-msan-aarch64-Linux :: Linux/xdrrec.cpp",
                        "SanitizerCommon-tsan-aarch64-Linux :: Linux/dn_expand.cpp",
                        "SanitizerCommon-tsan-aarch64-Linux :: Linux/pthread_mutex.cpp",
                        "SanitizerCommon-tsan-aarch64-Linux :: Linux/xdrrec.cpp",
                    ]
                )
            if api.platform.is_linux and api.platform.arch == "intel":
                filter_out_regexps.extend(
                    [
                        # TODO(https://issues.fuchsia.dev/405142443) Temporarily disable some msan tests
                        # as we sorted out the sysroot inconsistency issues.
                        # We might need disable them on linux-x64 builders as well when we roll them to
                        # Debian 12.
                        # Following tests failed due to the removal of sunrpc in glibc.
                        "MemorySanitizer-X86_64 :: Linux/mallinfo2.cpp",
                        "MemorySanitizer-X86_64 :: Linux/sunrpc.cpp",
                        "MemorySanitizer-X86_64 :: Linux/sunrpc_bytes.cpp",
                        "MemorySanitizer-X86_64 :: Linux/sunrpc_string.cpp",
                        "MemorySanitizer-lld-X86_64 :: Linux/mallinfo2.cpp",
                        "MemorySanitizer-lld-X86_64 :: Linux/sunrpc.cpp",
                        "MemorySanitizer-lld-X86_64 :: Linux/sunrpc_bytes.cpp",
                        "MemorySanitizer-lld-X86_64 :: Linux/sunrpc_string.cpp",
                        "ThreadSanitizer-x86_64 :: sunrpc.cpp",
                        # TODO(https://fxbug.dev/581510136): Re-enable once the Linux sysroot is updated.
                        # Following tests failed due to the fact that libclang_rt lacks interceptors.
                        "MemorySanitizer-X86_64 :: Linux/strlcpy_strlcat.c",
                        "MemorySanitizer-X86_64 :: fstat.cpp",
                        "MemorySanitizer-X86_64 :: fstat64.cpp",
                        "MemorySanitizer-X86_64 :: fstatat64.cpp",
                        "MemorySanitizer-X86_64 :: stat64.cpp",
                        "MemorySanitizer-lld-X86_64 :: Linux/strlcpy_strlcat.c",
                        "MemorySanitizer-lld-X86_64 :: fstat.cpp",
                        "MemorySanitizer-lld-X86_64 :: fstat64.cpp",
                        "MemorySanitizer-lld-X86_64 :: fstatat64.cpp",
                        "MemorySanitizer-lld-X86_64 :: stat64.cpp",
                        "MemorySanitizer-Unit :: ./Msan-x86_64-Test",
                        "MemorySanitizer-Unit :: ./Msan-x86_64-with-call-Test",
                        # TODO(https://fxbug.dev/582571452): Re-enable it once the issue is resolved.
                        "ThreadSanitizer-x86_64 :: thrd_race.c",
                        # Fail because lit checks the older sysroot glibc while running on a
                        # newer host glibc.
                        "MemorySanitizer-X86_64 :: preinit_array.cpp",
                        "MemorySanitizer-lld-X86_64 :: preinit_array.cpp",
                        "ThreadSanitizer-x86_64 :: getline_nohang.cpp",
                        # Unknown
                        "SanitizerCommon-asan-x86_64-Linux :: Linux/dn_expand.cpp",
                        "SanitizerCommon-asan-x86_64-Linux :: Linux/xdrrec.cpp",
                        "SanitizerCommon-msan-x86_64-Linux :: Linux/dn_expand.cpp",
                        "SanitizerCommon-msan-x86_64-Linux :: Linux/xdrrec.cpp",
                        "SanitizerCommon-tsan-x86_64-Linux :: Linux/dn_expand.cpp",
                        "SanitizerCommon-tsan-x86_64-Linux :: Linux/pthread_mutex.cpp",
                        "SanitizerCommon-tsan-x86_64-Linux :: Linux/xdrrec.cpp",
                    ]
                )
            if api.platform.is_mac:
                filter_out_regexps.extend(
                    [
                        "Clang-Unit :: libclangCrashTests/LibclangParseTest/UninstallAbortingLLVMFatalErrorHandler",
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
            try:
                with api.context(env=env):
                    maybe_run_tests("test", projects, ninja_jobs=ninja_jobs)
            except api.step.StepFailure:
                # Report the build failure rather than the test failure, since
                # the build step is the one that failed first.
                if build_failure:
                    raise build_failure
                raise
            if build_failure:
                raise build_failure

            # Trigger Rust builders
            if (
                props.rust_builders
                and host_platform == target_platform
                and target_platform in props.rust_builders
            ):
                api.toolchain.trigger_toolchain_build(
                    toolchain_name="rust_llvm",
                    gitiles_repository=props.remote,
                    gitiles_revision=revision,
                    properties={},
                    bucket=bucket,
                    builders=props.rust_builders[target_platform],
                    step_name="Schedule Rust toolchain build",
                )

        def maybe_upload(name: str, pkg_dir: config_types.Path) -> None:
            if props.upload_package and clang_version:
                # The published package has the same name for every platform.
                api.cipd_util.upload_package(
                    f"fuchsia/third_party/{name}/{target_platform}",
                    pkg_dir,
                    search_tag={"git_revision": revision},
                    repository=props.remote,
                    metadata=[("version", clang_version)],
                )

        # Upload clang package and do triggers if the tests didn't fail.
        maybe_upload("clang", pkg_dir)

        # TODO(phosek): move this logic to clang_trigger.py recipe.
        # Suppress triggering from the RBE-built tools for now.
        if (
            cas_digest
            and not props.use_rbe
            and target_platform
            not in [
                "linux-arm64",
                "windows-amd64",
            ]
        ):
            # Do a full integration build. This will use the just-built toolchain
            # to build all of Fuchsia to check whether there are any regressions.
            if props.builders and target_platform in props.builders:
                api.toolchain.trigger_build(
                    props.remote,
                    revision,
                    api.toolchain.CheckoutOverrides(
                        clang_toolchain=api.toolchain.CheckoutOverride(
                            cas_digest=cas_digest,
                            git_repository=props.remote,
                            git_revision=revision,
                        ),
                    ),
                    builders=props.builders[target_platform],
                    fuchsia_ref="refs/heads/releases/canary",
                    step_name="Trigger Clang canary builder",
                )
            if props.tot_builders and target_platform in props.tot_builders:
                api.toolchain.trigger_build(
                    props.remote,
                    revision,
                    api.toolchain.CheckoutOverrides(
                        clang_toolchain=api.toolchain.CheckoutOverride(
                            cas_digest=cas_digest,
                            git_repository=props.remote,
                            git_revision=revision,
                        ),
                    ),
                    builders=props.tot_builders[target_platform],
                    fuchsia_ref="refs/heads/main",
                    step_name="Trigger Clang canary ToT builder",
                )

        if cas_digest:
            api.toolchain.trigger_next_stage(
                toolchain_name="clang_toolchain",
                builders=props.next_stage_toolchain_builders.get(target_platform),
                bucket=props.next_stage_toolchain_builders_bucket,
                gitiles_repository=props.remote,
                gitiles_revision=revision,
                step_name="Schedule Next Stage Toolchain Build",
            )


# //zircon/public/gn/toolchain/clang.gni:clang_runtime sets the JSON schema.
#
# This function makes the prototype spec; debug and breakpad info is added by
# runtimes.py.
def make_runtimes_spec(clang_version: str) -> list[dict[str, Any]]:
    # TODO(fxbug.dev/27110): Ideally this would be done by the cmake build itself.
    runtimes = []
    for arch, has_hwasan in [("aarch64", True), ("riscv64", True), ("x86_64", False)]:
        for mode_ldflags in [[], ["-static-libstdc++"]]:
            for mode_sanitizer_cflags, mode_sanitizer_multilibs, mode_runtimes in [
                ([], [], []),
                (["-fsanitize=address"], ["asan"], ["libclang_rt.asan.so"]),
                (
                    ["-fsanitize=undefined"],
                    [],
                    ["libclang_rt.ubsan_standalone.so"],
                ),
            ] + (
                [
                    (
                        ["-fsanitize=hwaddress"],
                        ["hwasan"],
                        ["libclang_rt.hwasan.so"],
                    ),
                ]
                if has_hwasan
                else []
            ):
                target_triple = f"{arch}-unknown-fuchsia"
                target = [target_triple, f"{arch}-fuchsia"]
                runtime_dir = f"clang/{clang_version}/lib/{target_triple}"
                stdlib_dir = f"{target_triple}"
                mode_cflags = mode_sanitizer_cflags
                mode_multilib = "+".join(mode_sanitizer_multilibs)
                if mode_multilib:
                    mode_multilib += "/"
                runtime = [
                    {"dist": runtime_dir + "/" + soname} for soname in mode_runtimes
                ]
                if not mode_ldflags:
                    stdlib = [
                        {
                            "dist": stdlib_dir + "/" + mode_multilib + soname,
                            "name": soname.split(".")[0],
                        }
                        for soname in [
                            "libc++.so.2",
                            "libc++abi.so.1",
                            "libunwind.so.1",
                        ]
                    ]
                    runtime.extend(stdlib)

                runtimes.append(
                    {
                        "target": target,
                        "cflags": mode_cflags,
                        "ldflags": mode_ldflags,
                        "runtime": runtime,
                    }
                )

    return runtimes


def extract_trace_filename(api: DEPS, build_dir: config_types.Path, trace: str) -> str:
    if str(build_dir) not in trace:
        # trace file should be always in build_dir.
        # But if it happens, just upload it anyway
        # instead of throw an exception.
        return api.path.basename(trace)  # pragma: no cover
    relative_path = str(api.path.relpath(trace, build_dir))
    relative_path = relative_path.replace(api.path.sep, "_")
    return relative_path


def upload_crash_reproducer(
    api: DEPS,
    crashreports_dir: config_types.Path,
    gcs_bucket: str,
    build_id: str,
) -> None:
    with api.step.nest("upload crash reproducer"), api.context(infra_steps=True):
        temp = api.path.mkdtemp("reproducers")
        reproducers = api.file.glob_paths(
            "find reproducers",
            crashreports_dir,
            "*.sh",
            test_data=(str(crashreports_dir / "foo.sh"),),
        )
        for reproducer in reproducers:
            base = api.path.splitext(api.path.basename(reproducer))[0]
            files = api.file.glob_paths(
                f"find {base} files",
                crashreports_dir,
                f"{base}.*",
                test_data=(
                    str(crashreports_dir / "foo.sh"),
                    str(crashreports_dir / "foo.cpp"),
                ),
            )

            tgz_basename = f"{base}.tar.gz"
            tgz_path = temp / tgz_basename
            package = api.archive.package(crashreports_dir)
            for f in files:
                package.with_file(f)
            package.archive(f"create {tgz_basename}", tgz_path)
            api.gsutil.upload_namespaced_file(
                source=tgz_path,
                bucket=gcs_bucket,
                subpath=tgz_basename,
                namespace=build_id,
            )


def upload_cmake_logs(api: DEPS, build_dir: config_types.Path) -> None:
    with api.step.nest("collect cmake logs"):
        test_data = f"{build_dir.joinpath('CMakeFiles', 'CMakeConfigureLog.yaml')}\n"
        file_list = api.python3(
            "collect CMakeConfigureLog.yaml",
            [
                api.resource("find_files.py"),
                "--dir",
                build_dir,
                "--pattern",
                "**/CMakeConfigureLog.yaml",
            ],
            step_test_data=lambda: cast(
                raw_io_module.TEST_API, api.raw_io.test_api
            ).stream_output_text(test_data),
            stdout=api.raw_io.output_text(add_output_log=True),
        )
        file_paths = file_list.stdout.splitlines()
        for cmake_log_file in file_paths:
            rel_path = cmake_log_file[len(str(build_dir)) :]
            api.file.read_text(
                f"read {rel_path}",
                cmake_log_file,
            )


def upload_build_traces(
    api: DEPS,
    ninjatrace_available: bool,
    cipd_dir: config_types.Path,
    build_dir: config_types.Path,
    artifact_gcs_bucket: str,
    build_id: str,
) -> None:
    with api.step.nest("ninja log and traces"):
        test_data = f"{build_dir.joinpath(NINJA_LOG)}\n{build_dir.joinpath('test', NINJA_LOG)}\n"
        # api.path.glob does not handle long path on
        # windows, use a python3 script to mitigate
        # this issue. fxbug.dev/98099
        logs = api.python3(
            "collect .ninja.log",
            [
                api.resource("find_files.py"),
                "--dir",
                build_dir,
                "--pattern",
                f"**/{NINJA_LOG}",
            ],
            step_test_data=lambda: cast(
                raw_io_module.TEST_API, api.raw_io.test_api
            ).stream_output_text(test_data),
            stdout=api.raw_io.output_text(add_output_log=True),
        )
        log_paths = logs.stdout.splitlines()
        if not ninjatrace_available:
            # ninjatrace is not yet available on Linux-arm64 and Windows
            # platforms. Upload logs for offline analysis.
            with api.step.nest("upload ninja log"):
                for log_file in log_paths:
                    filename = extract_trace_filename(api, build_dir, log_file)
                    api.gsutil.upload_namespaced_file(
                        source=log_file,
                        bucket=artifact_gcs_bucket,
                        subpath=filename,
                        namespace=build_id,
                    )
                return
        trace_paths = []
        with api.step.nest("generate ninja traces"):
            for log_file in log_paths:
                trace = log_file + ".json"
                try:
                    api.step(
                        "ninjatrace",
                        [
                            cipd_dir.joinpath("ninjatrace", "ninjatrace"),
                            "-ninjalog",
                            log_file,
                            # TODO(haowei): add compdb
                            "-trace-json",
                            trace,
                        ],
                    )
                    trace_paths.append(trace)
                except api.step.StepFailure:  # pragma: no cover
                    pass
        with api.step.nest("upload traces"):
            for trace in trace_paths:
                filename = extract_trace_filename(api, build_dir, trace)
                # Upload may fail if service account don't have access to bucket.
                # Ignore the error for now since upload failures do not impact the
                # toolchain build process.
                try:
                    step = api.gsutil.upload_namespaced_file(
                        source=trace,
                        bucket=artifact_gcs_bucket,
                        subpath=filename,
                        namespace=build_id,
                    )
                    step.presentation.links["perfetto_ui"] = (
                        f"https://ui.perfetto.dev/#!?url={api.gsutil.unauthenticated_url(step.presentation.links[filename])}"
                    )
                except api.step.StepFailure:  # pragma: no cover
                    pass


def generate_clang_runtime_json(
    api: DEPS,
    pkg_dir: config_types.Path,
    cipd_dir: config_types.Path,
    use_breakpad: bool,
    clang_version: str,
) -> None:
    api.toolchain.strip_runtimes(
        "generate runtime.json",
        spec=make_runtimes_spec(clang_version),
        path=pkg_dir / "lib",
        build_id_subpath="debug/.build-id",
        readelf=cipd_dir.joinpath("bin", "llvm-readelf"),
        objcopy=cipd_dir.joinpath("bin", "llvm-objcopy"),
        dump_syms=(
            cipd_dir.joinpath("breakpad", "dump_syms", "dump_syms")
            if use_breakpad
            else None
        ),
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        return api.properties(json_format.ParseDict(kwargs, InputProperties()))

    builders = {
        "linux-amd64": ["fuchsia/linux-x64-builder"],
        "mac-amd64": ["fuchsia/mac-x64-builder"],
    }
    tot_builders = {
        "linux-amd64": ["fuchsia/linux-x64-builder-tot"],
    }
    lldb_builders = {
        "linux-amd64": ["lldb-linux-x64"],
    }
    rust_builders = {
        "linux-amd64": ["rust_llvm-linux-x64"],
    }
    next_stage_toolchain_builders = {
        "linux-amd64": ["clang-prod-unbounded-trigger"],
    }
    next_stage_toolchain_builders_bucket = "prod"
    for os in ("linux", "mac"):
        yield (
            api.test(f"ci_{os}_x64")
            + api.buildbucket.ci_build(
                project="fuchsia",
                bucket="ci",
                git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
                revision="a" * 40,
            )
            + api.platform.name(os)
            + properties(
                platform=os + "-amd64",
                enable_assertions=True,
                enable_backtraces=True,
                use_sanitizer="Address;Undefined",
                builders=builders,
                tot_builders=tot_builders,
                lldb_builders=lldb_builders,
                reverts=["b" * 40],
            )
        )

        yield (
            api.test(f"prod_{os}_x64")
            + api.buildbucket.ci_build(
                project="fuchsia",
                bucket="prod",
                git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
                revision="a" * 40,
            )
            + api.platform.name(os)
            + properties(
                platform=os + "-amd64",
                builders=builders,
                tot_builders=tot_builders,
                do_2stage=True,
                upload_package=True,
            )
        )

    yield (
        api.test("windows_amd64")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("win")
        + properties(
            platform="windows-amd64",
            do_2stage=True,
            builders=builders,
            tot_builders=tot_builders,
        )
    )

    yield (
        api.test("linux_arm64")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="prod",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform("linux", arch="arm", bits=64)
        + properties(
            platform="linux-arm64",
            do_2stage=True,
            builders=builders,
            tot_builders=tot_builders,
            upload_package=True,
            ml_inliner_cas_digest="hash" * 4,
        )
    )

    yield (
        api.test("linux_riscv64")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="prod",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform("linux", arch="intel", bits=64)
        + properties(
            platform="linux-riscv64",
            do_2stage=True,
            upload_package=False,
            builders=builders,
            tot_builders=tot_builders,
        )
    )

    yield (
        api.test("mac_arm64")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="prod",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("mac")
        + api.platform.bits(64)
        + properties(
            platform="mac-arm64",
            do_2stage=True,
            upload_package=False,
            builders=builders,
            tot_builders=tot_builders,
        )
    )

    yield (
        api.test("lld")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("mac")
        + properties(
            platform="mac-amd64",
            enable_lld=True,
            builders=builders,
            tot_builders=tot_builders,
        )
    )

    yield (
        api.test("lto")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + properties(
            platform="linux-amd64",
            lto_mode=LTOMode.FULL,
            builders=builders,
            tot_builders=tot_builders,
        )
    )

    yield (
        api.test("thinlto")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + properties(
            platform="linux-amd64",
            lto_mode=LTOMode.THIN,
            builders=builders,
            tot_builders=tot_builders,
        )
    )

    yield (
        api.test("rbe")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + properties(
            platform="linux-amd64",
            builders=builders,
            tot_builders=tot_builders,
            use_rbe=True,
        )
    )

    yield (
        api.test("clang_reproducer", status="FAILURE")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + properties(
            platform="linux-amd64",
            lto_mode=LTOMode.THIN,
            builders=builders,
            tot_builders=tot_builders,
        )
        + api.step_data("clang.build", retcode=1)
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
        + properties(
            platform="linux-amd64",
            enable_assertions=True,
            enable_backtraces=True,
            builders=builders,
            tot_builders=tot_builders,
            lldb_builders=lldb_builders,
            rust_builders=rust_builders,
            next_stage_toolchain_builders=next_stage_toolchain_builders,
            next_stage_toolchain_builders_bucket=next_stage_toolchain_builders_bucket,
            reverts=["b" * 40],
        )
    )

    def continue_after_failure_test(
        name: str, build_fails: bool, test_fails: bool
    ) -> recipe_test_api.TestData:
        test = (
            api.test(name, status="FAILURE")
            + api.buildbucket.ci_build(
                project="fuchsia",
                bucket="ci",
                git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
                revision="a" * 40,
            )
            + api.platform.name("linux")
            + properties(
                platform="linux-amd64",
                builders=builders,
                lldb_builders=lldb_builders,
                rust_builders=rust_builders,
                continue_after_failure=True,
            )
            + api.post_process(post_process.StepCommandContains, "clang.build", ["-k0"])
            + api.post_process(post_process.MustRun, "clang.test")
        )
        if build_fails:
            test += api.step_data("clang.build", retcode=1)
            test += api.post_process(post_process.SummaryMarkdownRE, "clang.build")
            test += api.post_process(
                post_process.DoesNotRun,
                "clang.install",
                "clang.Schedule LLDB build",
                "clang.Schedule Rust toolchain build",
            )
        if test_fails:
            test += api.step_data("clang.test", retcode=1)
        if not build_fails:
            test += api.post_process(post_process.SummaryMarkdownRE, "clang.test")
        return test + api.post_process(post_process.DropExpectation)

    # Build fails, tests still run and pass: fail on the build step.
    yield continue_after_failure_test(
        "continue_after_failure_build_failed",
        build_fails=True,
        test_fails=False,
    )
    # Build and tests fail: still fail on the build step, which failed first.
    yield continue_after_failure_test(
        "continue_after_failure_build_and_tests_failed",
        build_fails=True,
        test_fails=True,
    )
    # Build succeeds and tests fail: fail on the test step.
    yield continue_after_failure_test(
        "continue_after_failure_tests_failed",
        build_fails=False,
        test_fails=True,
    )
