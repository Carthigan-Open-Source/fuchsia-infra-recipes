# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building and uploading a cargo project's main binary to CIPD."""

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/archive",
    "fuchsia/cipd_util",
    "fuchsia/git",
    "fuchsia/macos_sdk",
    "fuchsia/status_check",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    "remote": Property(kind=str, help="URL of the git remote to clone and build."),
    "bin_name": Property(
        kind=str, help="The name of the binary produced by `cargo build --release`."
    ),
    "cipd_package": Property(
        kind=str, help="The name of the CIPD package to upload the binary to."
    ),
    "dry_run": Property(
        kind=bool, help="Whether this is being executed for a dry run or a real build."
    ),
    "features": Property(
        kind=List(str),
        default=(),
        help="List of cargo features to enable for the build.",
    ),
}

# we need clang for some package's buildscripts
CLANG_PKG = ("fuchsia/third_party/clang/${platform}", "integration")
# TODO(fxbug.dev/73442) use `integration` instead of `latest` for the rust package
RUST_PKG = ("fuchsia/third_party/rust/${platform}", "latest")


def RunSteps(api, remote, bin_name, cipd_package, dry_run, features):
    dir_name = remote.split("/")[-1]
    src_dir = api.path["start_dir"].join(dir_name)
    cipd_dir = api.path["start_dir"].join("cipd")
    with api.context(infra_steps=True):
        pkgs = api.cipd.EnsureFile()
        for pkg in [CLANG_PKG, RUST_PKG]:
            pkgs.add_package(*pkg)
        api.cipd.ensure(cipd_dir, pkgs)

        with api.step.nest("checkout"):
            revision = api.git.checkout_from_build_input(
                repo=remote,
                path=src_dir,
            )

    install_dir = api.path["start_dir"].join("install")
    with api.step.nest("build"), api.macos_sdk(), api.context(
        cwd=src_dir, env_prefixes={"PATH": [cipd_dir.join("bin")]}
    ):
        cargo_args = ["cargo", "build", "--release"]
        if features:
            cargo_args += ["--features", ",".join(features)]
        api.step("cargo build", cargo_args)

        api.file.ensure_directory("ensure the install directory exists", install_dir)
        api.file.move(
            "move binary to install directory",
            src_dir.join("target/release/" + bin_name),
            install_dir.join(bin_name),
        )

    if dry_run:
        api.archive.upload(install_dir, output_property="isolated")
    else:
        api.cipd_util.upload_package(
            cipd_package,
            install_dir,
            [api.cipd_util.DirectoryPath(install_dir)],
            {"git_revision": revision},
        )


def GenTests(api):
    test_remote = (
        "https://fuchsia.googlesource.com/third_party/github.com/rust-lang/rust-bindgen"
    )
    test_bin = "bindgen"
    test_cipd = "fuchsia/third_party/rust_bindgen/${platform}"
    yield api.status_check.test("ci") + api.platform.name("linux") + api.properties(
        remote=test_remote,
        bin_name=test_bin,
        cipd_package=test_cipd,
        dry_run=True,
    )
    yield api.status_check.test("prod") + api.platform.name("mac") + api.properties(
        remote=test_remote,
        bin_name=test_bin,
        cipd_package=test_cipd,
        dry_run=False,
        features=["bogus-feature-for-testing", "second-fake-feature"],
    )
