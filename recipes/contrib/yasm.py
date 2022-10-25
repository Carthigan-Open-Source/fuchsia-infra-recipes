# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Yasm."""

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest
from PB.recipes.fuchsia.contrib.yasm import InputProperties

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cas_util",
    "fuchsia/cipd_util",
    "fuchsia/git_checkout",
    "fuchsia/macos_sdk",
    "fuchsia/platform_util",
    "fuchsia/windows_sdk",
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

PROPERTIES = InputProperties

GIT_URL = "https://fuchsia.googlesource.com/third_party/yasm"

CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"


def relpath(api, path):
    return str(api.path.relpath(path, api.path["start_dir"]))


def slashes(api, path):
    # CMake only accept '/' as path delimiter. This helper function replaces '\'
    # with '/' on Windows platform.
    return path.replace("\\", "/") if api.platform.is_win else path


def RunSteps(api, props):
    host_platform = api.platform_util.host
    target_platform = (
        api.platform_util.platform(props.platform) if props.platform else host_platform
    )

    manifest = Manifest()

    src_dir = api.path["start_dir"].join("src", "yasm")
    _, revision = api.git_checkout(
        GIT_URL, path=src_dir, fallback_ref="refs/heads/upstream/master"
    )
    git_checkout = manifest.directories[relpath(api, src_dir)].git_checkout
    git_checkout.repo_url = GIT_URL
    git_checkout.revision = revision

    with api.step.nest("ensure packages"), api.context(infra_steps=True):
        cipd_dir = api.path["start_dir"].join("cipd")
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
        if api.platform.is_linux:
            pkgs.add_package(
                "fuchsia/third_party/sysroot/linux",
                "git_revision:47910c0625ad625def7d9e21c9213c91eb9cfa51",
                "sysroot",
            )
        pkgs.add_package(
            "fuchsia/third_party/cmake/${platform}",
            "integration",
        )
        pkgs.add_package(
            "fuchsia/third_party/ninja/${platform}",
            "integration",
        )
        ensured = api.cipd.ensure(cipd_dir, pkgs)
        for subdir, pins in ensured.items():
            directory = manifest.directories[relpath(api, cipd_dir.join(subdir))]
            directory.cipd_server_host = CIPD_SERVER_HOST
            for pin in pins:
                directory.cipd_package[pin.package].instance_id = pin.instance_id

    with api.macos_sdk(), api.windows_sdk():
        options = []
        if target_platform.is_win:
            options.extend(
                [
                    "-DCMAKE_ASM_COMPILER=%s" % cipd_dir.join("bin", "clang-cl.exe"),
                    "-DCMAKE_C_COMPILER=%s" % cipd_dir.join("bin", "clang-cl.exe"),
                    "-DCMAKE_CXX_COMPILER=%s" % cipd_dir.join("bin", "clang-cl.exe"),
                    "-DCMAKE_MAKE_PROGRAM=%s" % cipd_dir.join("ninja.exe"),
                    "-DCMAKE_SYSROOT=%s" % api.windows_sdk.sdk_dir,
                    "-DCMAKE_MT=mt.exe",
                    "-DCMAKE_RC=rc.exe",
                ]
            )
        else:
            options.extend(
                [
                    "-DCMAKE_ASM_COMPILER=%s" % cipd_dir.join("bin", "clang"),
                    "-DCMAKE_C_COMPILER=%s" % cipd_dir.join("bin", "clang"),
                    "-DCMAKE_CXX_COMPILER=%s" % cipd_dir.join("bin", "clang++"),
                    "-DCMAKE_MAKE_PROGRAM=%s" % cipd_dir.join("ninja"),
                ]
            )
        if target_platform.is_linux:
            options.extend(["-DCMAKE_SYSROOT=%s" % cipd_dir.join("sysroot")])
        if target_platform.is_mac:
            options.extend(
                [
                    "-DCMAKE_SYSROOT=%s"
                    % api.step(
                        "xcrun",
                        ["xcrun", "--sdk", "macosx", "--show-sdk-path"],
                        stdout=api.raw_io.output_text(
                            name="sdk-path", add_output_log=True
                        ),
                        step_test_data=lambda: api.raw_io.test_api.stream_output_text(
                            "/some/xcode/path"
                        ),
                    ).stdout.strip(),
                ]
                + [
                    "-DCMAKE_%s_LINKER_FLAGS=-nostdlib++ %s"
                    % (mode, cipd_dir.join("lib", "libc++.a"))
                    for mode in ["SHARED", "MODULE", "EXE"]
                ]
            )

        build_dir = api.path["start_dir"].join("src", "yasm-build")
        api.step(
            "configure",
            [
                cipd_dir.join("bin", "cmake"),
                "-S",
                src_dir,
                "-B",
                build_dir,
                "-G",
                "Ninja",
                "-DCMAKE_INSTALL_PREFIX=",
                "-DCMAKE_BUILD_TYPE=Release",
                "-DBUILD_SHARED_LIBS=OFF",
            ]
            + [slashes(api, option) for option in options],
        )

        install_dir = api.path["start_dir"].join("yasm")
        with api.context(env={"DESTDIR": install_dir}):
            api.step(
                "build",
                [
                    cipd_dir.join("ninja"),
                    "-C",
                    build_dir,
                    "install",
                ],
            )

    api.file.write_proto(
        "source manifest", install_dir.join("source_manifest.json"), manifest, "JSONPB"
    )

    # Upload the installation to CAS.
    api.cas_util.upload(install_dir, output_property="isolated")

    if api.buildbucket.builder_id.bucket == "prod":
        # Upload the installation to CIPD for production builds.
        api.cipd_util.upload_package(
            "fuchsia/third_party/yasm/%s" % target_platform,
            install_dir,
            search_tag={"git_revision": revision},
        )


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
