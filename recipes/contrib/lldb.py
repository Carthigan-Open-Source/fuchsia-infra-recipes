# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building LLDB"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest
from PB.recipes.fuchsia.contrib.lldb import InputProperties, LTOMode

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git_checkout as git_checkout_module,
    go as go_module,
    macos_sdk as macos_sdk_module,
    ninja as ninja_module,
    platform_util as platform_util_module,
    raw_result as raw_result_module,
    rbe as rbe_module,
    resultdb_util as resultdb_util_module,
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
    url as url_module,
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
    toolchain: toolchain_module.API
    toolchain_3p_libs: toolchain_3p_libs_module.API
    url: url_module.API
    windows_sdk: windows_sdk_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"
CPYTHON_VERSION = "3.11.4"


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
    host_platform = api.platform_util.host
    target_platform = (
        api.platform_util.platform(props.platform) if props.platform else host_platform
    )
    staging_dir = api.path.start_dir
    pkg_dir = staging_dir / "lldb_install"
    api.file.ensure_directory("create pkg dir", pkg_dir)
    manifest = Manifest()

    cipd_dir = ensure_llvm_deps_prebuilts(
        api,
        fetch_make=not target_platform.is_win,
        fetch_toolchain=not props.cas_digest,
        manifest=manifest,
    )
    toolchain_dir = cipd_dir / "clang"
    # TODO: Integrate buildbucket properties.
    if props.cas_digest:
        api.cas_util.download(props.cas_digest, toolchain_dir)

    llvm_dir, revision = api.git_checkout(props.remote, fallback_ref=props.revision)
    git_checkout = manifest.directories[str(llvm_dir)].git_checkout
    git_checkout.repo_url = props.remote
    git_checkout.revision = revision
    env_prefixes = {"PATH": [cipd_dir.joinpath("bin"), toolchain_dir.joinpath("bin")]}
    if api.platform.is_linux:
        env_prefixes["PATH"].append(cipd_dir.joinpath("binutils-gdb", "bin"))
    target_triple = target_platform.triple
    host_triple = host_platform.triple
    linux_sysroot = cipd_dir.joinpath("linux")

    should_build_ncurses = target_platform.platform not in ("windows-amd64",)
    should_build_cpython = (
        host_platform.platform == target_platform.platform
        and target_platform.platform != "windows-amd64"
    )
    should_fetch_cpython = (
        host_platform.platform == target_platform.platform
        and target_platform.platform == "windows-amd64"
    )
    should_run_lldb_test = should_build_cpython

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
            "lto_option": LTOMode.Name(props.lto_mode).title(),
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
        arguments.update(
            api.toolchain.toolchain_base_args(api.platform.name, toolchain_dir)
        )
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

        build_dir = staging_dir.joinpath("llvm_build")
        api.file.ensure_directory("create llvm build dir", build_dir)
        if api.platform.is_mac:
            options.extend(
                [
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-nostdlib++ {toolchain_dir.joinpath('lib', 'libc++.a')}"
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
            "CLANG": str(arguments["cc"]),
        }
        compiler_wrapper = None
        if use_rbe:
            compiler_wrapper = api.rbe.cxx_compiler_wrapper()
            arguments["compiler_wrapper"] = compiler_wrapper
            options.extend(api.toolchain.compiler_wrapper_flags())

        with api.step.nest("build llvm dependencies"):
            options.append("-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON")
            host_dep_libs = api.toolchain_3p_libs(
                toolchain_dir=toolchain_dir,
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

            ncurses_install_dir: config_types.Path | None = None
            libedit_install_dir: config_types.Path | None = None
            cpython_install_dir: config_types.Path | None = None
            python_major_minor: str | None = None

            if should_build_ncurses:
                ncurses_install_dir = host_dep_libs.ncurses.build(host_triple)
                libedit_install_dir = host_dep_libs.libedit.build(
                    host_triple, ncurses_install_dir
                )
                curses_libraries = ncurses_install_dir / "lib" / "libncurses.a"
                options.extend(
                    [
                        "-DLLDB_ENABLE_CURSES=ON",
                        "-DLLDB_EDITLINE_USE_WCHAR=ON",
                        f"-DCURSES_INCLUDE_DIRS={ncurses_install_dir / 'include'};{ncurses_install_dir / 'include' / 'ncurses'}",
                        f"-DCURSES_LIBRARIES={curses_libraries}",
                        f"-DPANEL_LIBRARIES={ncurses_install_dir / 'lib' / 'libpanel.a'}",
                        f"-DTINFO_LIBRARIES={curses_libraries}",
                        "-DLLVM_ENABLE_TERMINFO=FORCE_ON",
                        f"-DTerminfo_LIBRARIES={ncurses_install_dir / 'lib' / 'libncurses.a'}",
                        "-DLLVM_ENABLE_LIBEDIT=FORCE_ON",
                        "-DLLDB_ENABLE_LIBEDIT=ON",
                        f"-DLibEdit_INCLUDE_DIRS={libedit_install_dir / 'include'}",
                        f"-DLibEdit_LIBRARIES={libedit_install_dir / 'lib', 'libedit.a'};{ncurses_install_dir / 'lib' / 'libncurses.a'}",
                    ]
                )

            if should_build_cpython:
                assert libedit_install_dir is not None
                assert ncurses_install_dir is not None
                libffi_install_dir = host_dep_libs.libffi.build(host_triple)
                cpython_install_dir = host_dep_libs.cpython.build(
                    target_triple=host_triple,
                    libedit_install_dir=libedit_install_dir,
                    libffi_install_dir=libffi_install_dir,
                    ncurses_install_dir=ncurses_install_dir,
                    zlib_install_dir=zlib_install_dir,
                )
                api.cas_util.upload(
                    cpython_install_dir, output_property="cpython_isolated"
                )
                python_major_minor = host_dep_libs.cpython.python_major_minor
                api.file.copytree(
                    "copy python3 to lldb install dir",
                    cpython_install_dir,
                    pkg_dir / "python3",
                )

            if should_fetch_cpython:
                cpython_install_dir = pkg_dir / "python3"
                api.file.ensure_directory(
                    "create cpython install dir", cpython_install_dir
                )
                # TODO: build cpython on Windows.
                fetch_and_extract_windows_python(
                    api, CPYTHON_VERSION, cpython_install_dir
                )
                python_major_minor = host_dep_libs.cpython.python_major_minor

        if should_build_cpython:
            assert cpython_install_dir is not None
            api.file.copytree(
                "copy python libraries to build dir",
                cpython_install_dir,
                build_dir / "python3",
            )
            api.file.copytree(
                "copy python libraries to unit test dir",
                cpython_install_dir,
                build_dir.joinpath(
                    "tools", "lldb", "unittests", "ScriptInterpreter", "python3"
                ),
            )
        python3_libraries = None
        python3_rpath = None
        if api.platform.is_mac:
            if should_build_cpython:
                assert cpython_install_dir is not None
                assert python_major_minor is not None
                python3_rpath = "@loader_path/../python3"
                python3_libraries = (
                    f"{cpython_install_dir}/lib/lib{python_major_minor}.dylib"
                )
                # On Darwin, LLDB defaults to building the script interpreter
                # plugins as separate dylibs that locate libpython at runtime
                # by searching for a Python(3).framework. We bundle a plain
                # libpython3.X.dylib under python3/lib instead, which that
                # search can't find, so link Python directly into liblldb and
                # let the rpath above resolve it (like we do on Linux).
                # See https://fxbug.dev/570700523.
                options.append("-DLLDB_ENABLE_DYNAMIC_SCRIPTINTERPRETERS=OFF")
            options.append(
                "-DLLDB_USE_SYSTEM_DEBUGSERVER=ON",
            )
        elif should_build_cpython or should_fetch_cpython:
            assert cpython_install_dir is not None
            assert python_major_minor is not None
            python3_rpath = "$ORIGIN/../python3/lib"
            if api.platform.is_win:
                python3_libraries = f"{cpython_install_dir}/libs/{python_major_minor.replace('.', '')}.lib"
            else:
                python3_libraries = (
                    f"{cpython_install_dir}/lib/lib{python_major_minor}.so.1.0"
                )
        options.extend(
            [
                "-DFUCHSIA_ENABLE_LLDB=ON",
                f"-DLLDB_ENABLE_PYTHON={'ON' if (should_build_cpython or should_fetch_cpython) else 'OFF'}",
            ]
        )
        if should_build_ncurses:
            assert ncurses_install_dir is not None
            assert libedit_install_dir is not None
            options.extend(
                [
                    "-DLLDB_ENABLE_CURSES=ON",
                    # Libedit requires ncurses for terminfo, but the wide
                    # character header check in LLDB does not include any
                    # library dependencies.
                    "-DLLDB_EDITLINE_USE_WCHAR=ON",
                    "-DCURSES_INCLUDE_DIRS="
                    + f"{ncurses_install_dir}/include;{ncurses_install_dir}/include/ncurses",
                    "-DCURSES_LIBRARIES=" + f"{ncurses_install_dir}/lib/libncurses.a",
                    "-DPANEL_LIBRARIES=" + f"{ncurses_install_dir}/lib/libpanel.a",
                    "-DLLVM_ENABLE_TERMINFO=FORCE_ON",
                    "-DTerminfo_LIBRARIES=" + f"{ncurses_install_dir}/lib/libncurses.a",
                    "-DLLVM_ENABLE_LIBEDIT=FORCE_ON",
                    "-DLLDB_ENABLE_LIBEDIT=ON",
                    "-DLibEdit_INCLUDE_DIRS=" + f"{libedit_install_dir}/include",
                    "-DLibEdit_LIBRARIES="
                    + f"{libedit_install_dir}/lib/libedit.a;{ncurses_install_dir}/lib/libncurses.a",
                ]
            )
        if should_build_cpython or should_fetch_cpython:
            options.extend(
                [
                    "-DLLDB_EMBED_PYTHON_HOME=ON",
                    # Python directories are searched for in
                    # $PYTHONHOME/lib/python<MAJOR>.<MINOR>, relative to
                    # liblldb
                    "-DLLDB_PYTHON_HOME=../python3",
                    f"-DPython3_LIBRARIES={python3_libraries}",
                    f"-DPython3_RPATH={python3_rpath}",
                    "-DLLDB_TEST_USER_ARGS=--skip-category=pexpect",
                ]
            )
            if should_build_cpython:
                assert cpython_install_dir is not None
                assert python_major_minor is not None
                options.extend(
                    [
                        # This is the path to install the LLDB python packages to relative to the prefix.
                        # The autodetect script doesn't like the fake prefix and defaults to lib/python<x.xx>.
                        f"-DLLDB_PYTHON_RELATIVE_PATH=python3/lib/{python_major_minor}/site-packages",
                        f"-DPython3_EXECUTABLE={cpython_install_dir / 'bin' / 'python3'}",
                        f"-DPython3_INCLUDE_DIRS={cpython_install_dir / 'include' / python_major_minor}",
                    ]
                )
            if should_fetch_cpython:
                assert cpython_install_dir is not None
                options.extend(
                    [
                        # This is the path to install the LLDB python packages to relative to the prefix.
                        # The autodetect script doesn't like the fake prefix and defaults to lib/python<x.xx>.
                        "-DLLDB_PYTHON_RELATIVE_PATH=python3/lib/site-packages",
                        f"-DPython3_EXECUTABLE={cpython_install_dir / 'python.exe'}",
                        f"-DPython3_INCLUDE_DIRS={cpython_install_dir / 'include'}",
                    ]
                )
            if api.platform.is_win:
                # On windows, cmake cannot find swig automatically even though it is
                # placed in PATH. Use SWIG_DIR and SWIG_EXECUTABLE to explicitly to
                # configure it.
                options.extend(
                    [
                        "-DSWIG_DIR=" + f"{cipd_dir / 'Lib'}",
                        "-DSWIG_EXECUTABLE=" + f"{cipd_dir / 'swig.exe'}",
                        "-DLLDB_INCLUDE_TESTS=OFF",
                    ]
                )
        # Finished building LLVM dependencies.

        # Configure lldb
        options.extend(
            [
                "-DLLVM_ENABLE_LLD=ON",
                f"-DLLVM_ENABLE_ASSERTIONS={props.enable_assertions}",
                f"-DLLVM_ENABLE_BACKTRACES={props.enable_backtraces}",
                "-DLLDB_ENABLE_LZMA=OFF",
                "-DCMAKE_BUILD_TYPE=Release",
                "-DLLVM_ENABLE_PROJECTS=clang;lldb",
                f"-DLLVM_DIR={toolchain_dir}",
                "-DLLDB_TEST_COMPILER={cc}",
                f"-DLLVM_TOOLS_DIR={toolchain_dir / 'bin'}",
                f"-DLLDB_LIT_TOOLS_DIR={toolchain_dir / 'bin'}",
                "-DLLVM_DISTRIBUTIONS=Debugger",
                "-DLLVM_Debugger_DISTRIBUTION_COMPONENTS=lldb;liblldb;lldb-server;lldb-argdumper;lldb-dap;lldb-python-scripts",
            ]
        )

        options.append(
            f"-DLLVM_LIT_ARGS=--resultdb-output={api.resultdb_util.resultdb_filename} -v"
        )

        if api.platform.is_mac:
            # These will be set in cmake on Linux. Only Mac needs these.
            options.extend(
                [
                    "-DLLDB_HAS_LIBCXX=ON",
                    f"-DLIBCXX_LIBRARY_DIR={toolchain_dir / 'lib'}",
                    f"-DLIBCXX_GENERATED_INCLUDE_DIR={toolchain_dir / 'include' / 'c++' / 'v1'}",
                ]
            )

        # LLDB test is OOMing on linux-arm64 and macOS during linking with Full
        # LTO. Cap link job parallelism to mitigate that.
        if (
            (host_platform.is_linux or host_platform.is_mac)
            and host_platform.arch == "arm64"
        ) and props.lto_mode == LTOMode.FULL:
            options.append("-DLLVM_PARALLEL_LINK_JOBS=4")

        with api.step.nest("build and install lldb"), api.context(env=env):
            api.cmake(
                step_name="configure",
                src_dir=llvm_dir / "llvm",
                build_dir=build_dir,
                extra_args=[option.format(**arguments) for option in options],
            )
            api.file.read_text(
                "read CMakeConfigureLog.yaml",
                build_dir.joinpath("CMakeFiles", "CMakeConfigureLog.yaml"),
            )
            targets = ["debugger-distribution"]
            api.ninja(
                "build",
                targets,
                ninja_jobs=ninja_jobs,
                build_dir=build_dir,
            )
            env_install = dict(env)

            api.ninja(
                "build",
                targets,
                ninja_jobs=ninja_jobs,
                build_dir=build_dir,
            )
            env_install["DESTDIR"] = str(pkg_dir)
            targets = ["install-debugger-distribution"]
            with api.context(env=env_install):
                api.ninja(
                    "install",
                    targets,
                    ninja_jobs=ninja_jobs,
                    build_dir=build_dir,
                )
            clang_version = api.toolchain.read_clang_version_from_build(
                build_dir, False
            )

        with api.step.nest("upload"), api.context(env=env):
            api.toolchain.generate_license(
                llvm_dir=llvm_dir,
                pkg_dir=pkg_dir,
                projects=["clang", "llvm"],
                libxml2_src_dir=host_dep_libs.libxml2.src_dir,
                zlib_src_dir=host_dep_libs.zlib.src_dir,
                boringssl_src_dir=host_dep_libs.boringssl.src_dir,
                ncurses_src_dir=(
                    host_dep_libs.ncurses.src_dir if should_build_ncurses else None
                ),
                libedit_src_dir=(
                    host_dep_libs.libedit.src_dir if should_build_ncurses else None
                ),
                libffi_src_dir=(
                    host_dep_libs.libffi.src_dir if should_build_cpython else None
                ),
                cpython_src_dir=(
                    host_dep_libs.cpython.src_dir if should_build_cpython else None
                ),
                is_lldb=True,
            )
            api.cas_util.upload(pkg_dir, output_property="lldb_isolated")

        with api.step.nest("test lldb"), api.context(env=env):
            xfail_tests = [
                # http://fxbug.dev/132371
                "lldb-api :: commands/expression/import-std-module/array/TestArrayFromStdModule.py",
                "lldb-api :: commands/expression/import-std-module/deque-basic/TestDequeFromStdModule.py",
                "lldb-api :: commands/expression/import-std-module/deque-dbg-info-content/TestDbgInfoContentDequeFromStdModule.py",
                "lldb-api :: commands/expression/import-std-module/queue/TestQueueFromStdModule.py",
                "lldb-api :: commands/expression/import-std-module/vector-dbg-info-content/TestDbgInfoContentVectorFromStdModule.py",
                # http://fxbug.dev/132375
                "lldb-api :: functionalities/data-formatter/data-formatter-stl/libcxx/function/TestLibCxxFunction.py",
                "lldb-api :: lang/cpp/std-function-step-into-callable/TestStdFunctionStepIntoCallable.py",
                # http://fxbug.dev/132431
                "lldb-api :: lang/cpp/stl/TestStdCXXDisassembly.py",
            ]
            filter_regexps = []
            filter_out_regexps = [
                # Fail to build test application
                "data-formatter-stl/(generic|libstdcpp)",
                "functionalities/postmortem/FreeBSDKernel/TestFreeBSDKernelVMCore.py",
                "iohandler/unicode/TestUnicode.py",
                # TODO(fxbug.dev/331486430): TestConcurrentVFork potentially leave a few process without
                # cleaning up, causing the test to time out. Disable it for now.
                "functionalities/fork/concurrent_vfork/TestConcurrentVFork.py",
                # TODO(https://issues.fuchsia.dev/337293279) Once we can
                # handle psutil tests, TestDAP_console.py should be removed
                # from this list
                "tools/lldb-dap/console/TestDAP_console.py",
                # Flaky tests
                "functionalities/thread/concurrent_events/TestConcurrentSignalWatch.py",
                "functionalities/thread/concurrent_events/TestConcurrentSignalWatchBreak.py",
                # Missing python deps _bz
                "functionalities/postmortem/FreeBSD-Kernel-Core/TestFreeBSDKernelVMCore.py",
                # Missing python deps _ssl
                "symstore/TestSymStore.py",
            ]
            check_target = "check-lldb"
            if api.platform.is_mac:
                # Just run a smoke test. See http://fxbug.dev/319159788.
                # Only build/run the API testsuite since LIT_FILTER restricts
                # execution to lldb-api expression tests and skips all
                # unit/shell tests.
                check_target = "check-lldb-api"
                filter_regexps.append("commands/expression")
                # TODO(fxbug.dev/472513402): Disable a few tests that only fail on mac.
                # These test failures are not related to upstream changes.
                filter_out_regexps.extend(
                    [
                        "lldb-api :: commands/expression/import-std-module/basic/TestImportStdModule.py",
                        "lldb-api :: commands/expression/import-std-module/conflicts/TestStdModuleWithConflicts.py",
                        "lldb-api :: commands/expression/import-std-module/forward_list-dbg-info-content/TestDbgInfoContentForwardListFromStdModule.py",
                        "lldb-api :: commands/expression/import-std-module/iterator/TestIteratorFromStdModule.py",
                        "lldb-api :: commands/expression/import-std-module/non-module-type-separation/TestNonModuleTypeSeparation.py",
                        "lldb-api :: commands/expression/import-std-module/retry-with-std-module/TestRetryWithStdModule.py",
                        "lldb-api :: commands/expression/import-std-module/shared_ptr-dbg-info-content/TestSharedPtrDbgInfoContentFromStdModule.py",
                        "lldb-api :: commands/expression/import-std-module/shared_ptr/TestSharedPtrFromStdModule.py",
                        "lldb-api :: commands/expression/import-std-module/unique_ptr-dbg-info-content/TestUniquePtrDbgInfoContent.py",
                        "lldb-api :: commands/expression/import-std-module/unique_ptr/TestUniquePtrFromStdModule.py",
                        "lldb-api :: commands/expression/import-std-module/weak_ptr-dbg-info-content/TestDbgInfoContentWeakPtrFromStdModule.py",
                        "lldb-api :: commands/expression/import-std-module/weak_ptr/TestWeakPtrFromStdModule.py",
                        # TODO(fxbug.dev/552529056): Disable PtrAuth tests on
                        # mac. Their failures need further debugging and might
                        # be related to the test environment differences.
                        "lldb-api :: commands/expression/ptrauth-auth-traps/TestPtrAuthAuthTraps.py",
                        "lldb-api :: commands/expression/ptrauth-objc/TestPtrAuthObjectiveC.py",
                        "lldb-api :: commands/expression/ptrauth-vtable/TestPtrAuthVTableExpressions.py",
                        "lldb-api :: commands/expression/ptrauth-weak-symbols/TestPtrauthWeakSymbols.py",
                        "lldb-api :: commands/expression/ptrauth/TestPtrAuthExpressions.py",
                    ]
                )

            if target_platform != "linux-arm64":
                xfail_tests.extend(
                    [
                        # http://fxbug.dev/132425
                        "lldb-api :: lang/c/calling-conventions/TestCCallingConventions.py",
                    ]
                )
            if should_run_lldb_test or props.enable_lldb_test:
                assert cpython_install_dir is not None
                with api.context(
                    env={
                        "LIT_XFAIL": ";".join(xfail_tests),
                        "LIT_FILTER": "|".join(filter_regexps),
                        "LIT_FILTER_OUT": "|".join(filter_out_regexps),
                    }
                ):
                    # Separately test lldb and upload it if those tests succeed.
                    # If this step fails, it prevents uploading lldb but not clang.

                    with (
                        api.resultdb_util.upload_to_resultdb(build_dir),
                        api.context(env=env, env_prefixes=env_prefixes),
                    ):
                        api.ninja(
                            "check lldb",
                            [
                                "-k0",
                                check_target,
                            ],
                            build_dir=build_dir,
                            ninja_jobs=ninja_jobs,
                        )

                    api.step(
                        "uninstall Python packages",
                        [
                            cpython_install_dir / "bin" / "python3",
                            "-m",
                            "pip",
                            "uninstall",
                            "--yes",
                            "packaging",
                        ],
                    )
        if props.upload_package:
            api.cipd_util.upload_package(
                f"fuchsia/third_party/lldb/{target_platform}",
                pkg_dir,
                search_tag={"git_revision": revision},
                repository=props.remote,
                metadata=[("version", clang_version)],
            )


def fetch_and_extract_windows_python(
    api: DEPS, py_version: str, install_dir: config_types.Path
) -> None:
    list_of_installers = [
        f"https://www.python.org/ftp/python/{py_version}/amd64/core.msi",
        f"https://www.python.org/ftp/python/{py_version}/amd64/dev.msi",
        f"https://www.python.org/ftp/python/{py_version}/amd64/doc.msi",
        f"https://www.python.org/ftp/python/{py_version}/amd64/exe.msi",
        f"https://www.python.org/ftp/python/{py_version}/amd64/lib.msi",
    ]
    download_dir = api.path.start_dir / "msi"
    api.file.ensure_directory("create python download dir", download_dir)
    downloaded_installer = []
    with api.step.nest("fetch cpython"):
        for item in list_of_installers:
            filename = item.split("/")[-1].strip()
            file_path = download_dir / filename
            api.url.get_file(item, file_path, step_name=f"Download {filename}")
            downloaded_installer.append(file_path)
    with api.step.nest("extract cpython"):
        for item in downloaded_installer:
            filename = str(item)
            api.step(
                f"install {filename}",
                [
                    "msiexec.exe",
                    "/a",
                    item,
                    f"targetdir={install_dir}",
                    "/quiet",
                ],
            )


def ensure_llvm_deps_prebuilts(
    api: DEPS,
    manifest: Manifest,
    fetch_make: bool = False,
    fetch_toolchain: bool = True,
) -> config_types.Path:
    with api.step.nest("ensure packages"):
        cipd_dir = api.path.start_dir.joinpath("cipd")
        pkgs = api.cipd.EnsureFile()

        if fetch_toolchain:
            pkgs.add_package(
                "fuchsia/third_party/clang/${platform}", "integration", "clang"
            )
        pkgs.add_package(
            "fuchsia/third_party/sysroot/linux",
            "integration",
            "linux",
        )
        pkgs.add_package("infra/3pp/tools/swig/${platform}", "latest")
        if api.platform.is_linux:
            # TODO: Remove this once we update compiler-rt to no longer assume binutils.
            pkgs.add_package(
                "fuchsia/third_party/binutils-gdb/${platform}",
                "git_revision:9030a82d6f700e03ab143f0d002e9f21ae2fd52f",
                "binutils-gdb",
            )
        if fetch_make:
            pkgs.add_package("fuchsia/third_party/make/${platform}", "version:4.3")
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
        + api.properties(
            InputProperties(
                cas_digest="a" * 40,
            )
        )
    )
    yield (
        api.test("prod_linux_arm")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="prod",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform(name="linux", bits=64, arch="arm")
        + api.properties(
            InputProperties(
                upload_package=True,
                lto_mode="FULL",
            )
        )
    )
    yield (
        api.test("prod_linux_x64")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="prod",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.properties(
            InputProperties(
                upload_package=True,
            )
        )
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
    yield (
        api.test("prod_mac_arm")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="prod",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform(name="mac", bits=64, arch="arm")
        + api.properties(
            InputProperties(
                upload_package=True,
                lto_mode=LTOMode.FULL,
            )
        )
        + api.post_process(
            post_process.StepCommandContains,
            "build and install lldb.configure",
            ["-DLLVM_PARALLEL_LINK_JOBS=4"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "test lldb.check lldb",
            ["-k0", "check-lldb-api"],
        )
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
