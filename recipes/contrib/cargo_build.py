# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building and uploading a cargo project's main binary to CIPD."""

from PB.recipes.fuchsia.contrib.cargo_build import InputProperties

DEPS = [
    "fuchsia/cas_util",
    "fuchsia/cipd_util",
    "fuchsia/git_checkout",
    "fuchsia/macos_sdk",
    "fuchsia/toolchain",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties

# we need clang for some package's buildscripts
CLANG_PKG = ("fuchsia/third_party/clang/${platform}", "integration")
# TODO(fxbug.dev/73442) use `integration` instead of `latest` for the rust package
RUST_HOST_PKG = ("fuchsia/third_party/rust/host/${platform}", "latest")


def RunSteps(api, props):
    cipd_dir = api.path["start_dir"].join("cipd")
    with api.context(infra_steps=True):
        pkgs = api.cipd.EnsureFile()
        for pkg in [CLANG_PKG, RUST_HOST_PKG]:
            pkgs.add_package(*pkg)

        # Add the Rust target package based on the current host
        host_platform = api.cipd_util.platform_name
        host_triple = api.toolchain.PLATFORM_TO_TRIPLE[host_platform].replace(
            "arm64-apple-darwin", "aarch64-apple-darwin"
        )
        pkgs.add_package(f"fuchsia/third_party/rust/target/{host_triple}", "latest")

        api.cipd.ensure(cipd_dir, pkgs)

    src_dir, revision = api.git_checkout(props.remote)

    install_dir = api.path["start_dir"].join("install")
    with api.step.nest("build"), api.macos_sdk(), api.context(
        cwd=src_dir, env_prefixes={"PATH": [cipd_dir.join("bin")]}
    ):
        cargo_args = ["cargo", "build", "--release", "--bin", props.bin_name]
        if props.features:
            cargo_args += ["--features", ",".join(props.features)]
        api.step("cargo build", cargo_args)

        api.file.ensure_directory("ensure the install directory exists", install_dir)
        api.file.move(
            "move binary to install directory",
            src_dir.join("target/release/" + props.bin_name),
            install_dir.join(props.bin_name),
        )

    if props.dry_run:
        api.cas_util.upload(install_dir, output_property="isolated")
    else:
        api.cipd_util.upload_package(
            props.cipd_package,
            install_dir,
            search_tag={"git_revision": revision},
        )


def GenTests(api):
    test_remote = (
        "https://fuchsia.googlesource.com/third_party/github.com/rust-lang/rust-bindgen"
    )
    test_bin = "bindgen"
    test_cipd = "fuchsia/third_party/rust_bindgen/${platform}"
    yield api.test("ci") + api.platform.name("linux") + api.properties(
        remote=test_remote,
        bin_name=test_bin,
        cipd_package=test_cipd,
        dry_run=True,
    )
    yield api.test("prod") + api.platform.name("mac") + api.properties(
        remote=test_remote,
        bin_name=test_bin,
        cipd_package=test_cipd,
        dry_run=False,
        features=["bogus-feature-for-testing", "second-fake-feature"],
    )
