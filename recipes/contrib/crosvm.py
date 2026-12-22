# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building crosvm."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.crosvm import InputProperties

from RECIPE_MODULES.fuchsia import (
    cas_util as cas_util_module,
    cipd_util as cipd_util_module,
    git as git_module,
    git_checkout as git_checkout_module,
    make as make_module,
    raw_result as raw_result_module,
    toolchain as toolchain_module,
    uploader_util as uploader_util_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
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
    git: git_module.API
    git_checkout: git_checkout_module.API
    make: make_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    toolchain: toolchain_module.API
    uploader_util: uploader_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    cipd: cipd_module.TEST_API
    git: git_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


# Bump this number whenever changing this recipe in ways that affect the
# package built without also changing any upstream revision pin.
RECIPE_SALT = ""

# There's no particular release branch/tag that seems appropriate to use, and crosvm
# aims to be stable on ToT main (and also compatible with pvmfw on ToT git_main).
CROSVM_REPO = "https://chromium.googlesource.com/crosvm/crosvm"
CROSVM_REF = "refs/heads/main"

# Comma-separated list of crosvm build features.
#
# This is default - gpu + gdb:
CROSVM_FEATURES = (
    "audio,balloon,config-file,document-features,qcow,usb,libvda-stub,net,slirp,gdb"
)

LIBCAP_REPO = "https://kernel.googlesource.com/pub/scm/libs/libcap/libcap.git"
LIBCAP_REF = "refs/tags/cap/v1.2.70"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout_dir, revision = api.git_checkout(
        CROSVM_REPO,
        fallback_ref=CROSVM_REF,
        submodules=True,
        recursive=True,
    )

    host_platform = api.cipd_util.platform_name
    package_name = f"fuchsia/third_party/crosvm/{host_platform}"
    result = api.uploader_util.prepare_checkout(
        pkg_name=package_name,
        checkout_dir=checkout_dir,
        current_revision=revision,
        ref=CROSVM_REF,
        search_tag_suffix="," + RECIPE_SALT if RECIPE_SALT else "",
        min_baking_delay_days=props.min_baking_delay_days,
        force_build=props.force_build,
        upload_package=props.upload_package,
    )
    if not result.should_build:
        return
    assert result.commit is not None
    revision = result.commit
    triple = api.toolchain.PLATFORM_TO_TRIPLE[host_platform]

    cipd_dir = api.path.start_dir / "cipd"
    with api.step.nest("ensure packages"), api.context(infra_steps=True):
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package("fuchsia/third_party/clang/${platform}", "integration")

        # We need a newer sysroot as crosvm expects to make calls to memfd_create() and
        # mlock2(), which the usual sysroot does not provide.
        pkgs.add_package(
            "fuchsia/third_party/sysroot/focal",
            "git_revision:702eb9654703a7cec1cadf93a7e3aa269d053943",
            "sysroot",
        )

        # The pkg-config crate, used by the crosvm build, shells out to
        # `pkg-config`.
        pkgs.add_package(
            "fuchsia/third_party/pkg-config/${platform}",
            "version:0.29.2",
        )
        pkgs.add_package(
            "fuchsia/third_party/rust/host/${platform}",
            "latest_stable",
        )
        pkgs.add_package(
            f"fuchsia/third_party/rust/target/{triple}",
            "latest_stable",
        )
        api.cipd.ensure(cipd_dir, pkgs)

    sysroot = cipd_dir / "sysroot"

    pkg_dir = api.path.start_dir / "pkgconfig"
    api.file.ensure_directory("create pkgconfig", pkg_dir)

    bin_dir = cipd_dir / "bin"
    env = {
        "CC": str(bin_dir / "clang"),
        "CXX": str(bin_dir / "clang++"),
        "AR": str(bin_dir / "llvm-ar"),
        "LD": str(bin_dir / "ld.lld"),
        "RANLIB": str(bin_dir / "llvm-ranlib"),
        "OBJCOPY": str(bin_dir / "llvm-objcopy"),
    }

    with api.step.nest("libcap"):
        build_libcap(api, sysroot, pkg_dir, env)

    # The crosvm build prefers to ingest libminijail via a pkg config. It does have the
    # ability to build it itself, but that indirection would prevent us from controlling
    # it via the usual environment variables to use our toolchain and sysroot.
    # Accordingly, we build it explicitly here and install it in the pkgconfig.
    with api.step.nest("minijail"):
        minijail_root = checkout_dir / "third_party" / "minijail"
        build_libminijail(api, minijail_root, sysroot, pkg_dir, env)

        with api.context(cwd=minijail_root):
            # The crosvm build will execute a python script in the minijail repo that
            # attempts to import a module defined by a neighboring file called "parser";
            # this can conflict with the built-in "parser" module(!), so we apply a
            # simple rename (s/parser/policy_parser).
            api.git.apply_patchfile(api.resource("minijail.rename-parser-module.patch"))

            # TODO(https://fxbug.dev/42159023): The cargo build indirectly uses the
            # clang-sys crate for generating libminijail rust bindings, which requires
            # being able to find a libclang.so or a libclang.a. We do not desire to
            # install the former and do not yet distribute the latter (see bug).
            # Accordingly, we apply a git patch in the interim that provides the
            # generating bindings to the build directly.
            api.git.apply_patchfile(api.resource("minijail.skip-bindgen.patch"))

    sysroot_flag = f"--sysroot={sysroot}"
    lib_dirs = [
        sysroot,
        pkg_dir / "lib",
        cipd_dir / "lib" / "rustlib" / triple / "lib",
    ]
    link_args = [sysroot_flag] + [f"-L{lib}" for lib in lib_dirs]
    rustc_flags = [f"-Clink-arg={arg}" for arg in link_args]
    clangxx = env["CXX"]
    cargo_flags = [
        "--release",
        f"--target={triple}",
        "--no-default-features",
        f"--features={CROSVM_FEATURES}",
        f'--config=target.{triple}.linker="{clangxx}"',
        f"--config=target.{triple}.rustflags={rustc_flags!s}",
    ]

    env.update(
        {
            # We built libminijail ourselves and are supplying it via pkgconfig.
            "MINIJAIL_DO_NOT_BUILD": "1",
            "PKG_CONFIG_PATH": str(pkg_dir),
            "PKG_CONFIG_ALLOW_SYSTEM_CFLAGS": "0",
            "PKG_CONFIG_ALLOW_SYSTEM_LIBS": "0",
            "PKG_CONFIG_LIBDIR": str(pkg_dir / "lib" / "pkgconfig"),
            # Nice to have in the event of a build-time panic.
            "RUST_BACKTRACE": "full",
            # For any build scripts that do their own compilation.
            "CC": f"{env['CC']} {sysroot_flag}",
            "CXX": f"{env['CXX']} {sysroot_flag}",
        },
    )

    with api.context(cwd=checkout_dir, env=env, env_prefixes={"PATH": [bin_dir]}):
        api.step("build", ["cargo", "build", *cargo_flags])
        api.step("test", ["cargo", "test", *cargo_flags])

    # Package both the license and the stripped crosvm executable.
    artifact_dir = api.path.mkdtemp("artifacts")
    api.file.copy("copy LICENSE", checkout_dir / "LICENSE", artifact_dir)

    unstripped_crosvm = checkout_dir / "target" / triple / "release" / "crosvm"
    stripped_crosvm = artifact_dir / "crosvm"
    api.step(
        "strip crosvm",
        [bin_dir / "llvm-strip", unstripped_crosvm, "-o", stripped_crosvm],
    )

    # Unconditionally upload to CAS; this gives a simple view into the layout
    # of what might eventually be uploaded to CIPD.
    api.cas_util.upload(
        artifact_dir,
        output_property="isolated",
    )

    if props.upload_package:
        api.cipd_util.upload_package(
            package_name,
            artifact_dir,
            search_tag={
                "git_revision": revision + (f",{RECIPE_SALT}" if RECIPE_SALT else ""),
            },
            repository=CROSVM_REPO,
        )


# Builds libcap.a and installs it in the pkgconfig.
def build_libcap(
    api: DEPS,
    sysroot: config_types.Path,
    pkg_dir: config_types.Path,
    env: Mapping[str, config_types.Path | str],
) -> None:
    checkout_dir, _ = api.git_checkout(LIBCAP_REPO, fallback_ref=LIBCAP_REF)
    api.make(
        checkout_dir / "libcap",
        args=[
            "install",
            f"prefix={pkg_dir}",
            "lib=lib",
            f"COPTS=--sysroot={sysroot}",
            "SHARED=no",  # Build libcap.a and not libcap.so
            "PAM_CAP=no",  # Not needed
        ]
        + [f"{k}={v}" for k, v in env.items()],
        step_name="build",
    )


# Builds libminijail.a and installs it in the pkgconfig.
def build_libminijail(
    api: DEPS,
    root: config_types.Path,
    sysroot: config_types.Path,
    pkg_dir: config_types.Path,
    env: Mapping[str, str],
) -> None:
    out_dir = root / "out"
    env_copy = dict(env)
    env_copy.update(
        {
            # Build libminijail.pic.a and libminijail.pie.a.
            "BUILD_STATIC_LIBS": "yes",
            "CPPFLAGS": f"--sysroot={sysroot} -I{pkg_dir}/include -Wno-single-bit-bitfield-constant-conversion",
            # libminijail depends on libcap.
            "LDFLAGS": f"--sysroot={sysroot} -L{pkg_dir}/lib",
            "OUT": str(out_dir),
        },
    )
    with api.context(env=env_copy):
        api.make(root, step_name="build")

    with api.step.nest("pkgconfig installation"):
        api.file.copy(
            "libminijail.a",
            out_dir / "libminijail.pie.a",
            pkg_dir / "lib" / "libminijail.a",
        )
        api.file.copy(
            "libminijail.pc",
            root / "libminijail.pc.in",
            pkg_dir / "lib" / "pkgconfig" / "libminijail.pc",
        )
        api.file.copy(
            "libminijail.h ",
            root / "libminijail.h",
            pkg_dir / "include" / "libminijail.h ",
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("no-upload") + api.properties(InputProperties(upload_package=False))
    )
    yield (api.test("upload") + api.properties(InputProperties(upload_package=True)))

    yield (
        api.test("baking_delay_up_to_date")
        + api.properties(InputProperties(min_baking_delay_days=14, upload_package=True))
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.step_data(
            "prepare uploader checkout.check package up-to-date.cipd search fuchsia/third_party/crosvm/linux-amd64 git_revision:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            api.cipd.example_search("fuchsia/third_party/crosvm/linux-amd64"),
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
        api.test("baking_delay_build_needed")
        + api.properties(InputProperties(min_baking_delay_days=14, upload_package=True))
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
        api.test("baking_delay_immature_repo")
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
        + api.post_process(post_process.DoesNotRun, "ensure packages")
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("baking_delay_no_upload")
        + api.properties(
            InputProperties(min_baking_delay_days=14, upload_package=False)
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(
            post_process.DoesNotRun,
            "prepare uploader checkout.check package up-to-date",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )
