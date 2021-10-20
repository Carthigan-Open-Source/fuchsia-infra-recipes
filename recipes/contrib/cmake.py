# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building CMake."""

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest

import re

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/archive",
    "fuchsia/cipd_util",
    "fuchsia/git",
    "fuchsia/macos_sdk",
    "fuchsia/status_check",
    "fuchsia/windows_sdk",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

GIT_URL = "https://fuchsia.googlesource.com/third_party/github.com/Kitware/CMake"
CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"


def slashes(api, path):
    # CMake only accept '/' as path delimiter. This helper function replaces '\'
    # with '/' on Windows platform.
    return path.replace("\\", "/") if api.platform.is_win else path


def read_revision(api, source):
    regex = re.compile(r"CMake\_VERSION (\"[a-z0-9.-]+\")")
    match = regex.search(source)
    if match:
        return match.group(1).strip(' "')
    raise api.step.StepFailure("revision string not found")  # pragma no cover


def RunSteps(api):
    manifest = Manifest()

    with api.step.nest("checkout sources"), api.context(infra_steps=True):
        src_dir = api.path["start_dir"].join("cmake")
        revision = api.git.checkout_from_build_input(src_dir, GIT_URL)
        git_checkout = manifest.directories[str(src_dir)].git_checkout
        git_checkout.repo_url = GIT_URL
        git_checkout.revision = revision

    with api.step.nest("ensure packages"), api.context(infra_steps=True):
        cipd_dir = api.path["start_dir"].join("cipd")
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
        if api.platform.is_linux:
            pkgs.add_package(
                "fuchsia/sysroot/${platform}",
                "git_revision:a28dfa20af063e5ca00634024c85732e20220419",
                "sysroot",
            )
        if api.platform.is_win:
            pkgs.add_package("infra/cmake/${platform}", "version:3.16.1")
            pkgs.add_package("infra/ninja/${platform}", "version:1.9.0")
        else:
            pkgs.add_package("infra/3pp/tools/cmake/${platform}", "version:3.13.5")
            pkgs.add_package("infra/3pp/tools/ninja/${platform}", "version:1.9.0")
        ensured = api.cipd.ensure(cipd_dir, pkgs)
        for subdir, pins in ensured.items():
            directory = manifest.directories[str(cipd_dir.join(subdir))]
            directory.cipd_server_host = CIPD_SERVER_HOST
            for pin in pins:
                directory.cipd_package[pin.package].instance_id = pin.instance_id

    staging_dir = api.path.mkdtemp("cmake")
    build_dir = staging_dir.join("cmake_build_dir")
    api.file.ensure_directory("create build dir", build_dir)
    pkg_dir = staging_dir.join("cmake")
    api.file.ensure_directory("create pkg dir", pkg_dir)

    api.file.write_proto(
        "source manifest", pkg_dir.join("source_manifest.json"), manifest, "JSONPB"
    )

    arguments = {}

    with api.macos_sdk(), api.windows_sdk(), api.context(cwd=build_dir):
        if api.platform.is_win:
            arguments.update(
                {
                    "cc": cipd_dir.join("bin", "clang-cl.exe"),
                    "cxx": cipd_dir.join("bin", "clang-cl.exe"),
                    "ninja": cipd_dir.join("ninja.exe"),
                }
            )
        else:
            arguments.update(
                {
                    "cc": cipd_dir.join("bin", "clang"),
                    "cxx": cipd_dir.join("bin", "clang++"),
                    "ninja": cipd_dir.join("ninja"),
                }
            )

        options = [
            "-GNinja",
            "-DCMAKE_C_COMPILER={cc}",
            "-DCMAKE_CXX_COMPILER={cxx}",
            "-DCMAKE_ASM_COMPILER={cc}",
            "-DCMAKE_MAKE_PROGRAM={ninja}",
            "-DCMAKE_BUILD_TYPE=Release",
            "-DCMAKE_INSTALL_PREFIX=",
            "-DCMAKE_USE_OPENSSL=OFF",
            "-DCMake_BUILD_LTO=ON",
            # TODO(phosek): build ncurses?
            "-DBUILD_CursesDialog=OFF",
        ]
        if api.platform.is_linux:
            options.extend(["-DCMAKE_SYSROOT=%s" % cipd_dir.join("sysroot")])
        elif api.platform.is_mac:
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
        elif api.platform.is_win:
            options.extend(["-DCMAKE_SYSROOT=%s" % api.windows_sdk.sdk_dir])

        api.step(
            "configure",
            [cipd_dir.join("bin", "cmake")]
            + [slashes(api, option.format(**arguments)) for option in options]
            + [src_dir],
        )
        version_data = api.file.read_text(
            "read cmake revision",
            build_dir.join("Source", "cmVersionConfig.h"),
            test_data='\n#define CMake_VERSION "3.22.20211015-gc5ae200"\n',
        )
        cmake_version = read_revision(api, version_data)
        api.step("cmake version", None).presentation.step_text = cmake_version
        api.step("build", [cipd_dir.join("ninja")])
        # TODO: CMake tests are failing, disable them until we figure out why.
        # api.step('test', [cipd_dir.join('ninja'), 'test'])
        with api.context(env={"DESTDIR": pkg_dir}):
            # CMake does not have "install/strip" target on Windows.
            if api.platform.is_win:
                api.step("install", [cipd_dir.join("ninja"), "install"])
            else:
                api.step("install", [cipd_dir.join("ninja"), "install/strip"])

    # Upload the installation to CAS.
    api.archive.upload(pkg_dir, output_property="isolated")

    if api.buildbucket.builder_id.bucket == "prod":
        # Upload the installation to CIPD for production builds.
        api.cipd_util.upload_package(
            "fuchsia/third_party/cmake/${platform}",
            pkg_dir,
            [pkg_dir],
            {"git_revision": revision},
            repository=GIT_URL,
            metadata=[("version", cmake_version)],
        )


def GenTests(api):
    for platform in ("linux", "mac", "win"):
        yield (
            api.status_check.test(platform)
            + api.platform.name(platform)
            + api.buildbucket.ci_build(
                project="fuchsia",
                bucket="prod",
                git_repo=GIT_URL,
                revision="a" * 40,
            )
        )
