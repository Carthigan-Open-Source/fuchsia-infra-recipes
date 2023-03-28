# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building some Breakpad tools."""

from PB.recipes.fuchsia.contrib.breakpad_tools import InputProperties

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cipd_util",
    "fuchsia/git",
    "fuchsia/git_checkout",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/step",
]

BREAKPAD_GIT = "https://chromium.googlesource.com/breakpad/breakpad"
DEPOT_TOOLS_GIT = "https://chromium.googlesource.com/chromium/tools/depot_tools.git"
RUSTC_DEMANGLE_GIT = (
    "https://fuchsia.googlesource.com/third_party/github.com/rust-lang/rustc-demangle"
)

# TODO(fxbug.dev/73442) use `integration` instead of `latest` for the rust package
RUST_PKG = ("fuchsia/third_party/rust/${platform}", "latest")

PROPERTIES = InputProperties


def RunSteps(api, props):
    cipd_dir = api.path["start_dir"].join("cipd")
    with api.step.nest("ensure_packages"), api.context(infra_steps=True):
        pkgs = api.cipd.EnsureFile()
        for pkg in [RUST_PKG]:
            pkgs.add_package(*pkg)
        api.cipd.ensure(cipd_dir, pkgs)

    rustc_demangle_src, _ = api.git_checkout(RUSTC_DEMANGLE_GIT, revision="0.1.21")
    with api.step.nest("build rustc_demangle"), api.context(
        cwd=rustc_demangle_src, env_prefixes={"PATH": [cipd_dir.join("bin")]}
    ):
        cargo_args = ["--verbose", "-p=rustc-demangle-capi", "--release"]
        api.step("cargo build", ["cargo", "build"] + cargo_args)
        api.file.remove(
            "remove .so",
            rustc_demangle_src.join("target", "release", "librustc_demangle.so"),
        )

    url = props.url or BREAKPAD_GIT
    ref = props.ref or "refs/heads/main"
    revision = api.git.get_remote_branch_head(url, ref)

    with api.context(infra_steps=True):
        depot_tools_path, _ = api.git_checkout(DEPOT_TOOLS_GIT)

    # Use gclient to fetch the DEPS.
    tree_root_dir = api.path["start_dir"].join("breakpad")

    api.file.ensure_directory("makedirs breakpad", tree_root_dir)

    with api.context(
        infra_steps=True, cwd=tree_root_dir, env_prefixes={"PATH": [depot_tools_path]}
    ):
        # The gclient root is breakpad/.
        api.step(
            "gclient config",
            ["gclient", "config", "--name=src", "--unmanaged", "-v", url],
        )

        # This first sync seems redundant, but is necessary on a clean tree,
        # otherwise the root git repo won't yet have been pulled, so there won't be
        # anything for git to pin.
        api.step("gclient sync", ["gclient", "sync"])

        # The code is pulled by gclient sync inside breakpad/src, which is then
        # pinned to the specified revision.
        src_dir = tree_root_dir.join("src")
        with api.context(cwd=src_dir):
            api.step("pin git", ["git", "checkout", revision])

            # This sync updates the dependencies to those matching |revision| as
            # specified by DEPS in the root git repo.
            step = api.step(
                "gclient sync",
                ["gclient", "sync", "-v", "--output-json", api.json.output()],
            )
            step.presentation.properties["got_revision"] = revision

        # Build the two required tools, dump_syms and sym_upload using configure and
        # make.
        build_dir_relpath = ["src", "tools", api.platform.name]
        dump_syms_relpath = build_dir_relpath + ["dump_syms", "dump_syms"]
        build_dir = src_dir.join(*build_dir_relpath)
        dump_syms_file = src_dir.join(*dump_syms_relpath)
        with api.context(cwd=src_dir):
            api.step(
                "configure",
                [
                    "./configure",
                    "--with-rustc-demangle=" + api.path.abspath(rustc_demangle_src),
                ],
            )
            # make targets must be relative paths.
            api.step("build", ["make", api.path.join(*dump_syms_relpath)])

    # Create a cipd package definition and then register the package.
    if not api.buildbucket_util.is_tryjob:
        api.cipd_util.upload_package(
            "fuchsia/tools/breakpad/${platform}",
            build_dir,
            pkg_paths=[dump_syms_file],
            search_tag={"git_revision": revision},
            repository=url,
        )


def GenTests(api):
    yield (
        api.test("default")
        + api.git.get_remote_branch_head(
            "git ls-remote", "9eac2058b70615519b2c4d8c6bdbfca1bd079e39"
        )
    )
