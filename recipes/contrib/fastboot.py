# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and publishing fastboot to CIPD."""

from __future__ import annotations

import datetime

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cas_util",
    "fuchsia/cipd_util",
    "fuchsia/git",
    "fuchsia/macos_sdk",
    "fuchsia/raw_result",
    "fuchsia/repo",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/step",
]

ANDROID_SOURCE_REPO = "https://android.googlesource.com/platform/manifest"
FASTBOOT_CIPD_PKG = "fuchsia/third_party/fastboot/${platform}"

# The source file that checks whether the host filesystem is case-sensitive,
# and fails if not, along with the pattern that matches the invocation of that
# check within.
FILE_WITH_CASE_SENSITIVITY_CHECK = ("build", "soong", "ui", "build", "build.go")
CASE_SENSITIVITY_CHECK_PATTERN = "checkCaseSensitivity(ctx, config)"


@wrap_run_steps
def RunSteps(api):
    src_dir = api.path.start_dir.joinpath("android", "src")
    api.file.ensure_directory("ensure source directory", src_dir)
    with api.context(cwd=src_dir):
        api.repo.checkout_from_build_input(
            ANDROID_SOURCE_REPO,
            path=src_dir,
            fallback_ref="HEAD",
            timeout=datetime.timedelta(minutes=60),
        )

    if api.platform.is_mac:
        with api.step.nest("disable case-sensitivity check"):
            # Necessary hack! Disable the check so that we can build on macs.
            case_checking_file = src_dir.joinpath(*FILE_WITH_CASE_SENSITIVITY_CHECK)
            relpath = "/".join(FILE_WITH_CASE_SENSITIVITY_CHECK)
            contents = api.file.read_text(
                f"read in {relpath}",
                case_checking_file,
                test_data=f"blah\n{CASE_SENSITIVITY_CHECK_PATTERN}\nblah",
            )
            assert CASE_SENSITIVITY_CHECK_PATTERN in contents, (
                "missing expected case sensitivity check"
            )
            contents = contents.replace(CASE_SENSITIVITY_CHECK_PATTERN, "")
            api.file.write_text(
                f"write back to {relpath}", case_checking_file, contents
            )

    fastboot_dir = src_dir.joinpath("system", "core", "fastboot")
    with api.context(cwd=fastboot_dir):
        repository = api.git.get_remote_url("aosp")
        revision = api.git.get_hash()

    with (
        api.macos_sdk(),
        api.context(cwd=src_dir, env={"TARGET_RELEASE": "trunk_staging"}),
    ):
        soong_ui_script = src_dir.joinpath("build", "soong", "soong_ui.bash")
        android_host_os = {"linux": "linux", "mac": "darwin"}[api.platform.name]
        android_host_arch = {"intel": {64: "x86"}}[api.platform.arch][api.platform.bits]
        android_host_platform = f"{android_host_os}-{android_host_arch}"

        # Copy from the Android source out dir
        out_bin_dir = src_dir.joinpath("out", "host", android_host_platform, "bin")
        fastboot = out_bin_dir.joinpath("fastboot")

        api.step("build fastboot", [soong_ui_script, "--make-mode", "fastboot"])

    upload_paths = [fastboot]
    if api.buildbucket_util.is_dev_or_try:
        api.cas_util.upload(
            out_bin_dir, upload_paths=upload_paths, output_property="isolated"
        )
    else:
        api.cipd_util.upload_package(
            FASTBOOT_CIPD_PKG,
            out_bin_dir,
            pkg_paths=upload_paths,
            search_tag={"git_revision": revision},
            repository=repository,
        )


def GenTests(api):
    yield (
        api.test("mac")
        + api.platform.name("mac")
        + api.buildbucket.try_build(
            project="android",
            bucket="try",
            git_repo="https://android.googlesource.com/platform/system/core",
        )
    )
    yield (
        api.test("linux")
        + api.buildbucket.ci_build(
            project="android",
            bucket="ci",
            git_repo="https://android.googlesource.com/platform/system/core",
        )
    )
