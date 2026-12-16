# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for collecting Clang PGO training data."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipes.fuchsia.contrib.clang_ml_training import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    cmake as cmake_module,
    git_checkout as git_checkout_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
    toolchain as toolchain_module,
    zstd as zstd_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)

PYTHON_VERSION_COMPATIBILITY = "PY3"


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    cipd: cipd_module.API
    cmake: cmake_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    jiri: jiri_module.API
    path: path_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    toolchain: toolchain_module.API
    zstd: zstd_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.fuchsia_with_options(
        build_input=build_pb2.Build.Input(
            gitiles_commit=common_pb2.GitilesCommit(
                id=props.revision,
                project=props.project,
            ),
        ),
        project=props.project,
        manifest=props.manifest,
        remote=props.remote,
    )

    with api.context(cwd=checkout.root_dir):
        package_data = api.jiri.package(
            ["fuchsia/third_party/clang/${platform}"],
            test_data=[
                {
                    "name": "fuchsia/third_party/clang/${platform}",
                    "manifest": str(
                        checkout.root_dir.joinpath("integration", "prebuilts")
                    ),
                    "path": str(
                        checkout.root_dir.joinpath(
                            "prebuilt", "third_party", "clang", "linux-x64"
                        )
                    ),
                    "platforms": [
                        "linux-amd64",
                        "linux-arm64",
                        "mac-amd64",
                        "windows-amd64",
                    ],
                    "version": "git_revision:f52666985d7011b539f26f54e09a5c89b62dad56",
                }
            ],
        )
        assert len(package_data) == 1
        clang_version = package_data[0]["version"].split(":", 1)[1]

    with api.step.nest("prerequisites"):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/sdk/core/linux-amd64", "latest", "sdk")
        pkgs.add_package(
            "fuchsia/third_party/sysroot/linux",
            "integration",
            "linux",
        )
        pkgs.add_package(
            "fuchsia/third_party/ninja/${platform}",
            "integration",
        )
        api.cipd.ensure(cipd_dir, pkgs)
        sdk_dir = cipd_dir / "sdk"
        linux_dir = cipd_dir / "linux"

    with api.step.nest("zstd"):
        zstd_install_dir = api.path.start_dir / "zstd"
        api.zstd.build(
            cmake_extra_args=[
                f"-DCMAKE_MAKE_PROGRAM={cipd_dir / 'ninja'}",
                "-DCMAKE_INSTALL_PREFIX=%s" % zstd_install_dir,
                "-DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON",
                f"-DCMAKE_TOOLCHAIN_FILE={checkout.root_dir.joinpath('scripts', 'clang', 'ToolChain.cmake')}",
                "-DZSTD_BUILD_SHARED=OFF",
            ],
        )

    profiles_dir = checkout.root_dir / "out" / "profiles"
    api.file.ensure_directory("ensure profiles directory", profiles_dir)

    # llvm
    with api.step.nest("llvm"):
        llvm_src_dir, _ = api.git_checkout(
            "https://llvm.googlesource.com/llvm-project",
            revision=clang_version,
        )
        llvm_build_dir = api.path.start_dir / "llvm_build"
        options = [
            f"-DCMAKE_MAKE_PROGRAM={cipd_dir / 'ninja'}",
            "-DCMAKE_INSTALL_PREFIX=",
            f"-DPython3_EXECUTABLE={api.toolchain.python3_path}",
            "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG:BOOL=ON",
        ]
        options.extend(api.toolchain.toolchain_lto_flags("OFF"))
        options.extend(api.toolchain.zstd_deps_flags(zstd_install_dir))
        options.extend(
            api.toolchain.default_target_sysroot_flags(
                linux_sysroot=linux_dir,
                fuchsia_sdk=sdk_dir,
            )
        )
        options.extend(
            [
                "-DLLVM_BUILD_INSTRUMENTED=IR",
                "-DLLVM_PROFILE_DATA_DIR=%s" % profiles_dir,
                "-DCMAKE_TOOLCHAIN_FILE=%s"
                % checkout.root_dir.joinpath("scripts", "clang", "ToolChain.cmake"),
            ]
        )
        api.cmake(
            step_name="configure",
            src_dir=llvm_src_dir / "llvm",
            build_dir=llvm_build_dir,
            generator="Ninja",
            cache=llvm_src_dir.joinpath(
                "clang",
                "cmake",
                "caches",
                "Fuchsia-stage2.cmake",
            ),
            extra_args=options,
        )

        # Build the Clang distribution.
        api.step(
            "build",
            [
                cipd_dir / "ninja",
                "-C",
                llvm_build_dir,
                "toolchain-distribution",
            ],
        )

        # Create the Clang toolchain.
        clang_dir = checkout.root_dir / "prebuilt" / "third_party" / "clang" / "custom"
        with api.context(env={"DESTDIR": clang_dir}):
            api.step(
                "install",
                [
                    cipd_dir / "ninja",
                    "-C",
                    llvm_build_dir,
                    "install-toolchain-distribution",
                ],
            )
        api.step(
            "generate runtimes.json",
            cmd=[
                "vpython3",
                checkout.root_dir.joinpath("scripts", "clang", "generate_runtimes.py"),
                f"--clang-prefix={clang_dir}",
                f"--sdk-dir={sdk_dir}",
                f"--build-id-dir={clang_dir.joinpath('lib', 'debug', '.build-id')}",
            ],
            stdout=api.raw_io.output_text(
                leak_to=clang_dir.joinpath("lib", "runtime.json"), add_output_log=True
            ),
        )

        # Upload the Clang binaries to CAS.
        api.cas_util.upload(clang_dir, step_name="archive clang")

        # Use the just built Clang toolchain to build Fuchsia.
        checkout.clang_toolchain_dir = clang_dir

    # Use the just built Clang toolchain to build Fuchsia.
    api.build.clang_toolchain_dir = clang_dir

    with api.step.nest("profiles"):
        for target_arch, fint_params_path in props.fint_params_paths.items():
            build_dir = checkout.root_dir.joinpath("out", target_arch)
            # lld calls _Exit as a speedup, which prevents it from writing the PGO profiles.
            # Set the LLD_IN_TEST environment variable to avoid that behavior.
            with (
                api.context(
                    env={
                        "LLVM_PROFILE_FILE": profiles_dir.joinpath("%%8m.profraw"),
                        "LLD_IN_TEST": "1",
                    },
                    cwd=checkout.root_dir,
                ),
                api.step.nest(target_arch),
            ):
                # Build Fuchsia for each target architecture...
                api.build.with_options(
                    checkout=checkout,
                    fint_params_path=fint_params_path,
                    build_dir=build_dir,
                    clean_check=False,
                    allow_dirty=True,
                )

    api.step(
        "merge profile",
        [
            checkout.root_dir.joinpath(
                "prebuilt", "third_party", "clang", "linux-x64", "bin", "llvm-profdata"
            ),
            "merge",
            "-o",
            profiles_dir / "clang.profdata",
            profiles_dir,
        ],
    )

    api.cas_util.upload(
        profiles_dir,
        upload_paths=[profiles_dir / "clang.profdata"],
        step_name="archive profile",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test("bootstrap", bucket="prod")
        + api.properties(
            InputProperties(
                manifest="fuchsia",
                remote="https://fuchsia.googlesource.com/fuchsia",
                fint_params_paths={
                    "arm64": "specs/clang-ml-training-arm64.fint.textproto",
                    "x64": "specs/clang-ml-training-x64.fint.textproto",
                },
            )
        )
    )
