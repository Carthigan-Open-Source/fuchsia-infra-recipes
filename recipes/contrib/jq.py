# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building and uploading jq to CIPD."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.jq import InputProperties

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    git as git_module,
    git_checkout as git_checkout_module,
    macos_sdk as macos_sdk_module,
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
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    macos_sdk: macos_sdk_module.API
    path: path_module.API
    platform: platform_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    uploader_util: uploader_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    cipd: cipd_module.TEST_API
    git: git_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

JQ_REPO_URL = "https://fuchsia.googlesource.com/third_party/github.com/jqlang/jq"

# CIPD packages required for building jq.
CIPD_DEPENDENCIES = (
    ("fuchsia/third_party/autoconf/${platform}", "version:2.69"),
    ("fuchsia/third_party/automake/${platform}", "version:1.16.2"),
    ("fuchsia/third_party/bison/${platform}", "version:3.7"),
    ("fuchsia/third_party/clang/${platform}", "integration"),
    ("fuchsia/third_party/libtool/${platform}", "version:2.4.6"),
    ("fuchsia/third_party/m4/${platform}", "version:1.4.18"),
    ("fuchsia/third_party/make/${platform}", "version:4.3"),
)
LINUX_SYSROOT_PKG = (
    "fuchsia/third_party/sysroot/linux",
    "integration",
    "sysroot",
)


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    cipd_dir = api.path.start_dir / "cipd"
    with api.context(infra_steps=True):
        pkgs = api.cipd.EnsureFile()
        for pkg in CIPD_DEPENDENCIES:
            pkgs.add_package(*pkg)
        if api.platform.is_linux:
            pkgs.add_package(*LINUX_SYSROOT_PKG)
        api.cipd.ensure(cipd_dir, pkgs)

    src_dir, revision = api.git_checkout(JQ_REPO_URL, recursive=True, submodules=True)
    package_name = f"fuchsia/third_party/jq/{api.cipd_util.platform_name}"
    result = api.uploader_util.prepare_checkout(
        pkg_name=package_name,
        checkout_dir=src_dir,
        current_revision=revision,
        min_baking_delay_days=props.min_baking_delay_days,
        force_build=props.force_build,
        upload_package=not props.dry_run,
    )
    if not result.should_build:
        return
    assert result.commit is not None
    revision = result.commit

    install_dir = api.path.start_dir / "install"
    with (
        api.macos_sdk(),
        api.context(
            cwd=src_dir,
            env_prefixes={"PATH": [cipd_dir / "bin"]},
            # TODO(fxbug.dev/58251): remove environment variable when possible.
            env={"M4": str(cipd_dir.joinpath("bin", "m4"))},
        ),
    ):
        api.step(
            "autoreconf",
            ["autoreconf", "--verbose", "--install", "--force"],
        )

        configure_flags = [f"--sysroot={sysroot(api, cipd_dir)}", "-O3"]
        if not api.platform.is_mac:
            # TODO: LTO is currently failing on macOS
            configure_flags.append("-flto")
        configure_variables = {
            "CC": "clang",
            "CXX": "clang++",
            "CFLAGS": " ".join(configure_flags),
            "CPPFLAGS": " ".join(configure_flags),
            "CXXFLAGS": " ".join(configure_flags),
            "LDFLAGS": " ".join(configure_flags),
        }
        if api.platform.is_linux:
            configure_variables.update(
                {
                    "AR": "llvm-ar",
                    "RANLIB": "llvm-ranlib",
                    "NM": "llvm-nm",
                    "STRIP": "llvm-strip",
                    "OBJCOPY": "llvm-objcopy",
                }
            )

        api.step(
            "configure",
            [
                "./configure",
                "--without-oniguruma",
                "--prefix=",
                "--disable-dependency-tracking",
                "--disable-shared",
                "--enable-all-static",
            ]
            + sorted([f"{k}={v}" for k, v in configure_variables.items()]),
        )

        api.step("make", ["make", f"-j{int(api.platform.cpu_count)}"])
        if not api.platform.is_mac:
            # The shtests seem to fail the NO_COLOR tests on mac-arm64 due to
            # something around using `script` to make a fake tty not working
            # as expected.  All the other tests pass and I have no reason to
            # believe this is broken in any other way, so skip the tests on
            # macs.
            try:
                api.step("make check", ["make", "check"])
            finally:
                # Record the test suite log so we can see what failed
                try:
                    api.file.read_text(
                        "test-suite.log",
                        src_dir / "test-suite.log",
                        test_data="",
                    )
                except api.step.StepFailure:  # pragma: no cover
                    pass
        api.step(
            "make install",
            ["make", "install", f"DESTDIR={install_dir}"],
        )

    if props.dry_run:
        api.cas_util.upload(install_dir, output_property="isolated")
    else:
        api.cipd_util.upload_package(
            package_name,
            install_dir,
            search_tag={"git_revision": revision},
        )


def sysroot(api: DEPS, cipd_dir: config_types.Path) -> config_types.Path:
    if api.platform.is_linux:
        return cipd_dir / LINUX_SYSROOT_PKG[-1]
    elif api.platform.is_mac:
        # TODO(fxbug.dev/3043): Eventually use our own hermetic sysroot as for Linux.
        return api.macos_sdk.sysroot
    raise api.step.StepFailure("unsupported platform")  # pragma: no cover


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("mac") + api.platform.name("mac")
    yield (
        api.test("linux_dry_run")
        + api.properties(InputProperties(dry_run=True))
        + api.platform.name("linux")
    )

    yield (
        api.test("baking_delay_up_to_date")
        + api.platform.name("linux")
        + api.properties(InputProperties(min_baking_delay_days=14))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.step_data(
            "prepare uploader checkout.check package up-to-date.cipd search fuchsia/third_party/jq/linux-amd64 git_revision:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            api.cipd.example_search("fuchsia/third_party/jq/linux-amd64"),
        )
        + api.post_process(
            post_process.MustRun,
            "prepare uploader checkout.check package up-to-date",
        )
        + api.post_process(post_process.DoesNotRun, "configure")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("baking_delay_build_needed")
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
        + api.post_process(post_process.MustRun, "configure")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("baking_delay_immature_repo")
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
        + api.post_process(post_process.DoesNotRun, "configure")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("baking_delay_dry_run")
        + api.platform.name("linux")
        + api.properties(InputProperties(min_baking_delay_days=14, dry_run=True))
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
        + api.post_process(post_process.MustRun, "configure")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("baking_delay_force_build")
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
        + api.post_process(post_process.MustRun, "configure")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )
