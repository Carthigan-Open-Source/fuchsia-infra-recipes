# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Yasm."""

from __future__ import annotations

from recipe_engine import post_process

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest
from PB.recipes.fuchsia.contrib.yasm import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cas_util",
    "fuchsia/cipd_util",
    "fuchsia/cmake",
    "fuchsia/git",
    "fuchsia/git_checkout",
    "fuchsia/macos_sdk",
    "fuchsia/ninja",
    "fuchsia/platform_util",
    "fuchsia/raw_result",
    "fuchsia/uploader_util",
    "fuchsia/windows_sdk",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/proto",
    "recipe_engine/step",
]

PROPERTIES = InputProperties

GIT_URL = "https://fuchsia.googlesource.com/third_party/yasm"

CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"


@wrap_run_steps
def RunSteps(api, props):
    host_platform = api.platform_util.host
    target_platform = (
        api.platform_util.platform(props.platform) if props.platform else host_platform
    )

    manifest = Manifest()

    ref = "refs/heads/upstream/master"
    src_dir = api.path.start_dir.joinpath("src", "yasm")
    _, revision = api.git_checkout(
        GIT_URL,
        path=src_dir,
        fallback_ref=ref,
    )
    package_name = f"fuchsia/third_party/yasm/{target_platform}"
    upload_pkg = api.buildbucket.build.builder.bucket == "prod"
    result = api.uploader_util.prepare_checkout(
        pkg_name=package_name,
        checkout_dir=src_dir,
        current_revision=revision,
        ref=ref,
        min_baking_delay_days=props.min_baking_delay_days,
        force_build=props.force_build,
        upload_package=upload_pkg,
    )
    if not result.should_build:
        return
    revision = result.commit
    git_checkout = manifest.directories[relpath(api, src_dir)].git_checkout
    git_checkout.repo_url = GIT_URL
    git_checkout.revision = revision

    with api.step.nest("ensure packages"), api.context(infra_steps=True):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
        if api.platform.is_linux:
            pkgs.add_package(
                "fuchsia/third_party/sysroot/linux",
                "integration",
                "sysroot",
            )
        ensured = api.cipd.ensure(cipd_dir, pkgs)
        for subdir, pins in ensured.items():
            directory = manifest.directories[relpath(api, cipd_dir / subdir)]
            directory.cipd_server_host = CIPD_SERVER_HOST
            for pin in pins:
                directory.cipd_package[pin.package].instance_id = pin.instance_id

    with api.macos_sdk(), api.windows_sdk():
        options = []
        if target_platform.is_win:
            options.extend(
                [
                    f"-DCMAKE_ASM_COMPILER={cipd_dir.joinpath('bin', 'clang-cl.exe')}",
                    f"-DCMAKE_C_COMPILER={cipd_dir.joinpath('bin', 'clang-cl.exe')}",
                    f"-DCMAKE_CXX_COMPILER={cipd_dir.joinpath('bin', 'clang-cl.exe')}",
                    f"-DCMAKE_MAKE_PROGRAM={api.ninja.path}",
                    f"-DCMAKE_SYSROOT={api.windows_sdk.sdk_dir}",
                    "-DCMAKE_MT=mt.exe",
                    "-DCMAKE_RC=rc.exe",
                ]
            )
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
            options.extend([f"-DCMAKE_SYSROOT={cipd_dir / 'sysroot'}"])
        if target_platform.is_mac:
            options.extend(
                [f"-DCMAKE_SYSROOT={api.macos_sdk.sysroot}"]
                + [
                    f"-DCMAKE_{mode}_LINKER_FLAGS=-nostdlib++ {cipd_dir.joinpath('lib', 'libc++.a')}"
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            )

        build_dir = api.path.start_dir.joinpath("src", "yasm-build")
        install_dir = api.path.start_dir / "yasm"
        api.cmake.build_with_ninja(
            src_dir=src_dir,
            build_dir=build_dir,
            build_type="Release",
            extra_args=[
                "-DCMAKE_INSTALL_PREFIX=",
                "-DBUILD_SHARED_LIBS=OFF",
            ]
            + [slashes(api, option) for option in options],
            install_dir=install_dir,
        )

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
            package_name,
            install_dir,
            search_tag={"git_revision": revision},
        )


def relpath(api, path):
    return str(api.path.relpath(path, api.path.start_dir))


def slashes(api, path):
    # CMake only accept '/' as path delimiter. This helper function replaces '\'
    # with '/' on Windows platform.
    return path.replace("\\", "/") if api.platform.is_win else path


def GenTests(api):
    for platform in ("linux", "mac", "win"):
        yield (
            api.buildbucket_util.test(
                platform, bucket="prod", git_repo=GIT_URL, revision="a" * 40
            )
            + api.platform.name(platform)
        )

    yield (
        api.buildbucket_util.test(
            "cross", bucket="prod", git_repo=GIT_URL, revision="a" * 40
        )
        + api.platform.name("mac")
        + api.properties(platform="mac-arm64")
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_up_to_date",
            bucket="prod",
            git_repo=GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.properties(min_baking_delay_days=14)
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.step_data(
            f"prepare uploader checkout.check package up-to-date.cipd search fuchsia/third_party/yasm/linux-amd64 git_revision:{'b' * 40}",
            api.cipd.example_search("fuchsia/third_party/yasm/linux-amd64"),
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.check package up-to-date",
        )
        + api.post_process(post_process.DoesNotRun, "ensure packages")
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
        + api.properties(min_baking_delay_days=14)
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.checkout baked commit",
        )
        + api.post_process(post_process.MustRun, "ensure packages")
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
        + api.properties(min_baking_delay_days=14)
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "",
            retcode=128,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.no baked commit found; waiting for repository to mature",
        )
        + api.post_process(post_process.DoesNotRun, "ensure packages")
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
        + api.properties(min_baking_delay_days=14, force_build=True)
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
        + api.post_process(post_process.MustRun, "ensure packages")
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
        + api.properties(min_baking_delay_days=14)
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
        + api.post_process(post_process.MustRun, "ensure packages")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )
