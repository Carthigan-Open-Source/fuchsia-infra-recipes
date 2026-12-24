# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building an ARM Trusted Firmware BIOS for QEMU"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    cmake as cmake_module,
    git_checkout as git_checkout_module,
    ninja as ninja_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    cipd_util: cipd_util_module.API
    cmake: cmake_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    ninja: ninja_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API


# Bump this number whenever changing this recipe in ways that affect the
# package built without also changing any upstream revision pin.
RECIPE_SALT = "1"

TRUSTED_FIRMWARE_REPO = "https://fuchsia.googlesource.com/third_party/github.com/ARM-software/arm-trusted-firmware"
TRUSTED_FIRMWARE_REF = "refs/tags/v2.15.0"

UBOOT_REPO = "https://third-party-mirror.googlesource.com/u-boot"
UBOOT_REF = "refs/tags/upstream/v2026.01"

BORINGSSL_REPO = "https://boringssl.googlesource.com/boringssl"
BORINGSSL_REF = "refs/tags/0.20250514.0"


@wrap_run_steps
def RunSteps(api: DEPS) -> None:
    # * u-boot needs bison, clang for host, flex, gcc for target (u-boot is
    #   harder to build with clang), m4, and make.
    # * boringssl needs clang and make
    # * arm-trusted-firmware needs clang and make.
    cipd_dir = api.path.start_dir / "cipd"
    bin_dir = cipd_dir / "bin"
    with api.step.nest("ensure packages"):
        with api.context(infra_steps=True):
            pkgs = api.cipd.EnsureFile()
            pkgs.add_package("fuchsia/third_party/bison/${platform}", "version:3.7")
            pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")
            pkgs.add_package("fuchsia/third_party/flex/${platform}", "version:2.6.4")
            pkgs.add_package("fuchsia/third_party/gcc/${platform}", "integration")
            pkgs.add_package("fuchsia/third_party/m4/${platform}", "version:1.4.18")
            pkgs.add_package("fuchsia/third_party/make/${platform}", "version:4.3")
            api.cipd.ensure(cipd_dir, pkgs)

    boringssl_root, _ = api.git_checkout(BORINGSSL_REPO, fallback_ref=BORINGSSL_REF)
    uboot_root, uboot_revision = api.git_checkout(UBOOT_REPO, fallback_ref=UBOOT_REF)
    tf_root, tf_revision = api.git_checkout(
        TRUSTED_FIRMWARE_REPO,
        fallback_ref=TRUSTED_FIRMWARE_REF,
    )

    # boringssl is needed for a trusted firmware host tool used in the
    # creation of the firmware package.
    with api.step.nest("boringssl"):
        boringssl_install_dir = api.path.mkdtemp("bssl-install")
        api.cmake.build_with_ninja(
            src_dir=boringssl_root,
            extra_args=(
                # TODO(joshuaseaton): The following two flags should be
                # implicitly set.
                "-GNinja",
                f"-DCMAKE_MAKE_PROGRAM={api.ninja.path}",
                f"-DCMAKE_INSTALL_PREFIX={boringssl_install_dir}",
                f"-DCMAKE_C_COMPILER={bin_dir / 'clang'}",
                f"-DCMAKE_CXX_COMPILER={bin_dir / 'clang++'}",
                f"-DCMAKE_ASM_COMPILER={bin_dir / 'clang'}",
                f"-DCMAKE_LINKER={bin_dir / 'ld.lld'}",
                f"-DCMAKE_AR={bin_dir / 'llvm-ar'}",
                f"-DCMAKE_RANLIB={bin_dir / 'llvm-ranlib'}",
                "-DBUILD_TESTING=OFF",
            ),
        )

        # The trusted firmware build expects this to be present.
        api.file.symlink(
            "create bin/openssl symlink",
            source=boringssl_install_dir / "bin" / "bssl",
            linkname=boringssl_install_dir / "bin" / "openssl",
        )

    # The minimal requirement for our choice of BL33 is that it can
    # automatically load `-kernel` and `-initrd` specifications out of QEMU's
    # fw_cfg device. u-boot was a ready example.
    with api.step.nest("u-boot"):
        with api.context(cwd=uboot_root, env_prefixes={"PATH": [bin_dir]}):
            make_opts = [
                "CROSS_COMPILE=aarch64-elf-",
                "HOSTCC=clang",
                "HOSTCXX=clang++",
                # bison otherwise expects m4 at a specific location, despite it
                # already being on PATH.
                "M4=m4",
                "KBUILD_VERBOSE=1",
            ]
            api.step(
                "make qemu_arm64_defconfig",
                ["make", *make_opts, "qemu_arm64_defconfig"],
            )

            for opt, value in {
                # We don't need (or want) an interactive boot
                "CONFIG_BOOTDELAY": "0",
                # Not needed and auto-configures LIBCRYPTO by default
                "CONFIG_TOOLS_KWBIMAGE": "n",
                # Not needed and introduces an openssl dep
                "CONFIG_TOOLS_LIBCRYPTO": "n",
                # Not needed and introduces a gnutls dep
                "CONFIG_TOOLS_MKEFICAPSULE": "n",
            }.items():
                api.step(f"set {opt}", ["scripts/config", "--set-val", opt, value])

            # If the next step fails, .config contents are handy.
            api.file.read_text(
                ".config", uboot_root / ".config", test_data="CONFIG_TEST_OPT=y"
            )

            api.step("make", ["make", *make_opts, "u-boot.bin"])

    uboot = uboot_root / "u-boot.bin"

    with api.step.nest("trusted firmware"):
        with api.context(
            cwd=tf_root,
            env={"BL31_SOURCES": str(api.resource("qemu_trng.c"))},
            env_prefixes={"PATH": [bin_dir]},
        ):
            api.step(
                "make",
                [
                    "make",
                    "CC=clang",
                    "CPP=clang++",
                    "AR=llvm-ar",
                    "AS=clang",
                    "LD=ld.lld",
                    "HOSTCC=clang",
                    "HOSTCPP=clang++",
                    "HOSTLD=clang",
                    "FIPTOOL_CPPFLAGS=-Wno-c11-extensions",
                    f"OPENSSL_DIR={boringssl_install_dir}",
                    "PLAT=qemu",
                    # We use GIC3 in our arm64 QEMU TCG configuration.
                    "QEMU_USE_GIC_DRIVER=QEMU_GICV3",
                    f"BL33={uboot}",
                    "NEED_BL33=yes",  # Not autoconfigured when BL33 is set
                    "LOG_LEVEL=LOG_LEVEL_INFO",  # A logging nice-to-have
                    "TRNG_SUPPORT=1",
                    "qemu_fw.bios",
                ],
            )

    staging_root = api.path.mkdtemp(prefix="staging")
    for src, dest_dir in [
        (tf_root / "build" / "qemu" / "release" / "qemu_fw.bios", staging_root),
        (api.resource("README.md"), staging_root),
        (
            tf_root / "docs" / "license.rst",
            staging_root / "licenses" / "arm-trusted-firmware",
        ),
        (uboot_root / "COPYING", staging_root / "licenses" / "u-boot"),
    ]:
        if dest_dir != staging_root:
            dest_dir_rel = api.path.relpath(dest_dir, staging_root)
            api.file.ensure_directory(f"mkdir {dest_dir_rel}", dest_dir)

        dest = dest_dir / api.path.basename(src)
        dest_rel = api.path.relpath(dest, staging_root)
        api.file.copy(f"staging {dest_rel}", src, dest)

    if api.buildbucket_util.is_dev_or_try:
        api.cas_util.upload(staging_root)
    else:
        api.cipd_util.upload_package(
            "fuchsia/firmware/arm-trusted-firmware-qemu-bios",
            staging_root,
            search_tag={
                "version": f"arm-trusted-firmware={tf_revision};u-boot={uboot_revision}"
                + (f",{RECIPE_SALT}" if RECIPE_SALT else ""),
            },
            tags={
                "git_repository_arm-trusted-firmware": TRUSTED_FIRMWARE_REPO,
                "git_repository_u-boot": UBOOT_REPO,
            },
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.buildbucket_util.test("try", tryjob=True)
    yield api.buildbucket_util.test("prod")
