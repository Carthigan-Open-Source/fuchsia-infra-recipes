# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Bazel."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.common.proto.srcman.manifest import Manifest
from PB.recipes.fuchsia.contrib.bazel import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cipd_util as cipd_util_module,
    git as git_module,
    git_checkout as git_checkout_module,
    platform_util as platform_util_module,
    raw_result as raw_result_module,
    uploader_util as uploader_util_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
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
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    path: path_module.API
    platform_util: platform_util_module.API
    proto: proto_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    uploader_util: uploader_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    git: git_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

CIPD_SERVER_HOST = "chrome-infra-packages.appspot.com"

# Building Bazel from sources requires a previous version of
# Bazel to create a distribution archive. These constants provide
# the path and version of the corresponding CIPD package.
#
# This version was used to build the following Bazel sources successfully:
#
# - Bazel 8.5.1  (itself)
# - Bazel 8.6.0
# - Bazel 8.8.0
# - Bazel 9.2.0
#
BAZEL_BOOT_CIPD_PATH = "fuchsia/third_party/3pp/bazel"
BAZEL_BOOT_CIPD_VERSION = "version:2@8.5.1.8"

# The JDK package to use for building Bazel.
JDK_CIPD_PATH = "chromium/third_party/jdk"
JDK_CIPD_VERSION = "version:2@jdk-21.0.5+11.8fb6cd615f.cr4"

# Where to get the Bazel sources from, and which branch/tag to checkout.
BAZEL_GIT_URL = (
    "https://fuchsia.googlesource.com/third_party/github.com/bazelbuild/bazel"
)
BAZEL_VERSION = "8.5.1"
BAZEL_GIT_BRANCH = f"refs/heads/upstream/release-{BAZEL_VERSION}"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    host_platform = api.platform_util.host
    if not host_platform.is_linux:
        raise api.step.StepFailure("Only Linux is supported")
    if host_platform.platform not in ("linux-amd64"):
        raise api.step.StepFailure(  # pragma: no cover
            f"Unsupported platform {host_platform.platform}: only linux-amd64 is supported"
        )
    if props.platform and props.platform != host_platform.platform:
        raise api.step.StepFailure(
            f"Cross-compilation is not supported (host: {host_platform.platform}, target: {props.platform})"
        )

    target_platform = host_platform

    manifest = Manifest()
    src_dir, revision = api.git_checkout(BAZEL_GIT_URL, fallback_ref=BAZEL_GIT_BRANCH)

    # NOTE: A 3pp recipe downloads prebuilt binaries from official Bazel mirrors and
    # copies them into a CIPD archive at fuchsia/third_party/3pp/bazel.
    #
    # The current recipe uploads its artifacts at fuchsia/third_party/bazel instead.
    # This will allow removing the 3pp recipe in the future when all Fuchsia checkouts
    # use the path below to download their prebuilt Bazel version.
    package_name = f"fuchsia/third_party/bazel/{target_platform}"
    upload_pkg = props.upload_to_cipd
    result = api.uploader_util.prepare_checkout(
        pkg_name=package_name,
        checkout_dir=src_dir,
        current_revision=revision,
        ref=BAZEL_GIT_BRANCH,
        min_baking_delay_days=props.min_baking_delay_days,
        force_build=props.force_build,
        upload_package=upload_pkg,
    )
    if not result.should_build:
        return
    revision = result.commit
    git_checkout = manifest.directories[str(src_dir)].git_checkout
    git_checkout.repo_url = BAZEL_GIT_URL
    git_checkout.revision = revision
    api.step.empty("bazel version", step_text=BAZEL_VERSION)

    with api.step.nest("ensure packages"), api.context(infra_steps=True):
        cipd_dir = api.path.start_dir / "cipd"
        pkgs = api.cipd.EnsureFile()

        # Ensure the Fuchsia toolchain and Linux sysroot are used to build C++ binaries.
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
        pkgs.add_package(
            "fuchsia/third_party/sysroot/linux",
            "integration",
            "sysroot",
        )
        pkgs.add_package(
            BAZEL_BOOT_CIPD_PATH + "/${platform}",
            BAZEL_BOOT_CIPD_VERSION,
            "boot_bazel",
        )
        pkgs.add_package(
            JDK_CIPD_PATH,
            JDK_CIPD_VERSION,
            "jdk",
        )
        ensured = api.cipd.ensure(cipd_dir, pkgs)
        for subdir, pins in ensured.items():
            directory = manifest.directories[str(cipd_dir / subdir)]
            directory.cipd_server_host = CIPD_SERVER_HOST
            for pin in pins:
                directory.cipd_package[pin.package].instance_id = pin.instance_id

    staging_dir = api.path.mkdtemp("bazel")
    build_dir = staging_dir / "build"
    api.file.ensure_directory("create build dir", build_dir)
    install_dir = staging_dir / "install"
    api.file.ensure_directory("create install dir", install_dir)

    boot_bazel = props.boot_bazel or (cipd_dir.joinpath("boot_bazel", "bazel"))

    build_script = api.resource("build-bazel.sh")
    cmd = [
        build_script,
        f"--install-dir={install_dir}",
        f"--bazel-src-dir={src_dir}",
        f"--bazel-version={BAZEL_VERSION}",
        f"--build-dir={build_dir}",
        f"--clang-bindir={cipd_dir.joinpath('bin')}",
        f"--sysroot-dir={cipd_dir.joinpath('sysroot')}",
        f"--boot-bazel={boot_bazel}",
        f"--java-home={cipd_dir.joinpath('jdk')}",
    ]

    with api.context(env_prefixes={"PATH": [build_script.parent]}):
        api.step("build bazel", cmd)

    api.file.write_proto(
        "source manifest",
        install_dir / "source_manifest.json",
        manifest,
        api.proto.JSONPB,
    )

    if props.upload_to_cipd:
        # Upload the installation to CIPD for production builds.
        api.cipd_util.upload_package(
            package_name,
            install_dir,
            search_tag={"git_revision": revision},
            tags={"version": BAZEL_VERSION},
            repository=BAZEL_GIT_URL,
            metadata=[("version", BAZEL_VERSION)],
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test(
            "linux-amd64",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
    )

    yield (
        api.buildbucket_util.test(
            "try_linux-amd64",
            bucket="try",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
            tryjob=True,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
    )

    yield (
        api.buildbucket_util.test(
            "with_boot_bazel_override",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(boot_bazel="/path/to/custom/bazel"))
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_up_to_date",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(min_baking_delay_days=14, upload_to_cipd=True))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.step_data(
            f"prepare uploader checkout.check package up-to-date.cipd search fuchsia/third_party/bazel/linux-amd64 git_revision:{'b' * 40}",
            api.cipd.example_search("fuchsia/third_party/bazel/linux-amd64"),
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.check package up-to-date",
        )
        + api.post_process(post_process.DoesNotRun, "build bazel")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_build_needed",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(min_baking_delay_days=14, upload_to_cipd=True))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.checkout baked commit",
        )
        + api.post_process(post_process.MustRun, "build bazel")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_immature_repo",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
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
        + api.post_process(post_process.DoesNotRun, "build bazel")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_force_build",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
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
        + api.post_process(post_process.MustRun, "build bazel")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "baking_delay_tryjob",
            bucket="try",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
            tryjob=True,
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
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
        + api.post_process(post_process.MustRun, "build bazel")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "unsupported_mac",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
            status="FAILURE",
        )
        + api.platform.name("mac")
        + api.post_process(post_process.StatusFailure)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "unsupported_cross",
            bucket="prod",
            git_repo=BAZEL_GIT_URL,
            revision="a" * 40,
            status="FAILURE",
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(InputProperties(platform="linux-arm64"))
        + api.post_process(post_process.StatusFailure)
        + api.post_process(post_process.DropExpectation)
    )
