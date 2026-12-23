# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building CMake."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest
from PB.recipes.fuchsia.contrib.cmake import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git as git_module,
    git_checkout as git_checkout_module,
    go as go_module,
    linux_sdk as linux_sdk_module,
    macos_sdk as macos_sdk_module,
    ninja as ninja_module,
    platform_util as platform_util_module,
    raw_result as raw_result_module,
    toolchain_3p_libs as toolchain_3p_libs_module,
    uploader_util as uploader_util_module,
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
    cipd_util: cipd_util_module.API
    cmake: cmake_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    go: go_module.API
    linux_sdk: linux_sdk_module.API
    macos_sdk: macos_sdk_module.API
    ninja: ninja_module.API
    path: path_module.API
    platform: platform_module.API
    platform_util: platform_util_module.API
    proto: proto_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    toolchain_3p_libs: toolchain_3p_libs_module.API
    uploader_util: uploader_util_module.API
    windows_sdk: windows_sdk_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    git: git_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

BORINGSSL_GIT_URL = "https://boringssl.googlesource.com/boringssl"

GIT_URL = "https://fuchsia.googlesource.com/third_party/github.com/Kitware/CMake"

CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    host_platform = api.platform_util.host
    target_platform = (
        api.platform_util.platform(props.platform) if props.platform else host_platform
    )

    manifest = Manifest()

    with api.step.nest("ensure packages"), api.context(infra_steps=True):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
        if target_platform.is_win:
            pkgs.add_package(
                "fuchsia/third_party/yasm/${platform}",
                "git_revision:51af4082cc898b122b88f11fd34033fc00fad81e",
            )
        ensured = api.cipd.ensure(cipd_dir, pkgs)
        for subdir, pins in ensured.items():
            directory = manifest.directories[relpath(api, cipd_dir / subdir)]
            directory.cipd_server_host = CIPD_SERVER_HOST
            for pin in pins:
                directory.cipd_package[pin.package].instance_id = pin.instance_id

    with api.linux_sdk(), api.macos_sdk(), api.windows_sdk():
        options = []
        target_sysroot: config_types.Path | str | None = None
        if target_platform.is_win:
            options.extend(
                [
                    f"-DCMAKE_ASM_COMPILER={cipd_dir.joinpath('bin', 'clang-cl.exe')}",
                    f"-DCMAKE_C_COMPILER={cipd_dir.joinpath('bin', 'clang-cl.exe')}",
                    f"-DCMAKE_CXX_COMPILER={cipd_dir.joinpath('bin', 'clang-cl.exe')}",
                    f"-DCMAKE_MAKE_PROGRAM={api.ninja.path}",
                    f"-DCMAKE_SYSROOT={api.windows_sdk.sdk_dir}",
                    "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded",
                    "-DCMAKE_MT=mt.exe",
                    "-DCMAKE_RC=rc.exe",
                ]
            )
            target_sysroot = api.windows_sdk.sdk_dir
        else:
            options.extend(
                [
                    f"-DCMAKE_ASM_COMPILER={cipd_dir.joinpath('bin', 'clang')}",
                    f"-DCMAKE_C_COMPILER={cipd_dir.joinpath('bin', 'clang')}",
                    f"-DCMAKE_CXX_COMPILER={cipd_dir.joinpath('bin', 'clang++')}",
                    f"-DCMAKE_MAKE_PROGRAM={api.ninja.path}",
                ]
            )
        if target_platform.is_linux:
            options.extend([f"-DCMAKE_SYSROOT={api.linux_sdk.sysroot}"])
            target_sysroot = api.linux_sdk.sysroot
        if target_platform.is_mac:
            options.extend(
                [f"-DCMAKE_SYSROOT={api.macos_sdk.sysroot}"]
                + [
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-nostdlib++ {cipd_dir.joinpath('lib', 'libc++.a')}"
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            )
            target_sysroot = api.macos_sdk.sysroot
        if target_platform != host_platform:
            options.extend(
                [
                    f"-DCMAKE_C_COMPILER_TARGET={target_platform.triple}",
                    f"-DCMAKE_CXX_COMPILER_TARGET={target_platform.triple}",
                    f"-DCMAKE_ASM_COMPILER_TARGET={target_platform.triple}",
                    f"-DCMAKE_SYSTEM_NAME={target_platform.os.replace('mac', 'darwin').title()}",
                    f"-DCMAKE_SYSTEM_PROCESSOR={target_platform.arch.replace('amd64', 'x86_64').replace('arm64', 'aarch64')}",
                ]
            )

        with api.step.nest("boringssl"):
            dep_libs = api.toolchain_3p_libs(
                toolchain_dir=cipd_dir,
                sysroot_dir=target_sysroot,
                manifest=manifest,
            )
            boringssl_install_dir = dep_libs.boringssl.build(
                target_platform.triple,
                cmake_extra_args=[
                    "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                    f"-DGO_EXECUTABLE={api.go.go_root.joinpath('bin', 'go')}",
                ],
            )

        src_dir = api.path.start_dir.joinpath("src", "cmake")
        ref = "refs/heads/master"
        pkg_name = f"fuchsia/third_party/cmake/{target_platform}"
        _, revision = api.git_checkout(GIT_URL, path=src_dir, fallback_ref=ref)
        upload_pkg = api.buildbucket.build.builder.bucket == "prod"
        result = api.uploader_util.prepare_checkout(
            pkg_name=pkg_name,
            checkout_dir=src_dir,
            current_revision=revision,
            ref=ref,
            min_baking_delay_days=props.min_baking_delay_days,
            force_build=props.force_build,
            upload_package=upload_pkg,
        )
        if not result.should_build:
            return
        assert result.commit is not None
        revision = result.commit
        git_checkout = manifest.directories[relpath(api, src_dir)].git_checkout
        git_checkout.repo_url = GIT_URL
        git_checkout.revision = revision

        build_dir = api.path.start_dir.joinpath("src", "cmake-build")
        install_dir = api.path.start_dir / "cmake"
        api.cmake.build_with_ninja(
            src_dir=src_dir,
            build_dir=build_dir,
            install_dir=install_dir,
            install_cmd="install" if api.platform.is_win else "install/strip",
            build_type="Release",
            extra_args=[
                "-DCMAKE_INSTALL_PREFIX=",
                "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON",
                "-DCMAKE_USE_OPENSSL=ON",
                f"-DOpenSSL_DIR={boringssl_install_dir.joinpath('lib', 'cmake', 'OpenSSL')}",
                "-DCMake_BUILD_LTO=ON",
                # TODO(phosek): build ncurses?
                "-DBUILD_CursesDialog=OFF",
            ]
            + options,
        )

        version_data = api.file.read_text(
            "read cmake revision",
            build_dir.joinpath("Source", "cmVersionConfig.h"),
            test_data='\n#define CMake_VERSION "3.22.20211015-gc5ae200"\n',
        )
        regex = re.compile(r"CMake\_VERSION (\"[a-z0-9.-]+\")")
        match = regex.search(version_data)
        if not match:
            raise api.step.StepFailure("revision string not found")  # pragma: no cover
        cmake_version = match.group(1).strip(' "')
        api.step.empty("cmake version", step_text=cmake_version)
        # TODO: CMake tests are failing, disable them until we figure out why.
        # api.ninja("test", ["test"])

    api.file.write_proto(
        "source manifest",
        install_dir / "source_manifest.json",
        manifest,
        api.proto.JSONPB,
    )

    # Upload the installation to CAS.
    api.cas_util.upload(install_dir, output_property="isolated")

    if upload_pkg:
        # Upload the installation to CIPD for production builds.
        api.cipd_util.upload_package(
            pkg_name,
            install_dir,
            search_tag={"git_revision": revision},
            repository=GIT_URL,
            metadata=[("version", cmake_version)],
        )


def relpath(api: DEPS, path: config_types.Path) -> str:
    return str(api.path.relpath(path, api.path.start_dir))


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    for plat in ("linux", "mac", "win"):
        yield (
            api.buildbucket_util.test(
                plat, bucket="prod", git_repo=GIT_URL, revision="a" * 40
            )
            + api.platform.name(plat)
        )

    yield (
        api.buildbucket_util.test(
            "cross", bucket="prod", git_repo=GIT_URL, revision="a" * 40
        )
        + api.platform.name("mac")
        + api.properties(InputProperties(platform="mac-arm64"))
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_up_to_date",
            bucket="prod",
            git_repo=GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.properties(InputProperties(min_baking_delay_days=14))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.step_data(
            f"prepare uploader checkout.check package up-to-date.cipd search fuchsia/third_party/cmake/linux-amd64 git_revision:{'b' * 40}",
            api.cipd.example_search("fuchsia/third_party/cmake/linux-amd64"),
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.check package up-to-date",
        )
        + api.post_process(post_process.DoesNotRun, "build")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_build_needed",
            bucket="prod",
            git_repo=GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.properties(InputProperties(min_baking_delay_days=14))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.checkout baked commit",
        )
        + api.post_process(post_process.MustRun, "build")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_immature_repo",
            bucket="prod",
            git_repo=GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.properties(InputProperties(min_baking_delay_days=14))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "",
            retcode=128,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.no baked commit found; waiting for repository to mature",
        )
        + api.post_process(post_process.DoesNotRun, "build")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_force_build",
            bucket="prod",
            git_repo=GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.properties(InputProperties(min_baking_delay_days=14, force_build=True))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.checkout baked commit",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "prepare uploader checkout.check package up-to-date",
        )
        + api.post_process(post_process.MustRun, "build")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_tryjob",
            bucket="try",
            git_repo=GIT_URL,
            revision="a" * 40,
            tryjob=True,
        )
        + api.platform.name("linux")
        + api.properties(InputProperties(min_baking_delay_days=14))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.checkout baked commit",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "prepare uploader checkout.check package up-to-date",
        )
        + api.post_process(post_process.MustRun, "build")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )
