# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building goma client binaries."""

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/git",
    "fuchsia/go",
    "fuchsia/gn",
    "fuchsia/ninja",
    "fuchsia/upload",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "fuchsia/macos_sdk",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/python",
    "recipe_engine/step",
]

PROPERTIES = {
    "repository": Property(
        kind=str,
        help="git repository of goma client",
        default="https://chromium.googlesource.com/infra/goma/client",
    ),
    "revision": Property(
        kind=str, help="git revision/branch of goma server repository", default=""
    ),
    "dry_run": Property(
        kind=bool, help="Whether to upload goma client to CIPD.", default=False
    ),
}

GOMA_CLIENT_CIPD_PATH = "fuchsia/third_party/goma/client/${platform}"
DEPOT_TOOLS_GIT = "https://chromium.googlesource.com/chromium/tools/depot_tools.git"
GN_CIPD_PATH = "gn/gn/${platform}"
GN_CIPD_REVISION = "git_revision:222ae505623476f08fd5db3544d7a9e6a0b50472"
NINJA_CIPD_PATH = "infra/ninja/${platform}"
NINJA_CIPD_REVISION = "version:1.9.0"


def RunSteps(api, repository, revision, dry_run):
    # Ensure GN
    pkgs = api.cipd.EnsureFile()
    pkgs.add_package(GN_CIPD_PATH, GN_CIPD_REVISION)
    pkgs.add_package(NINJA_CIPD_PATH, NINJA_CIPD_REVISION)
    cipd_dir = api.path["start_dir"].join("cipd")
    api.cipd.ensure(cipd_dir, pkgs)
    api.gn.set_path(cipd_dir.join("gn"))
    api.ninja.set_path(cipd_dir.join("ninja"))

    if not revision:
        gitiles_commit = api.buildbucket.build_input.gitiles_commit
        if gitiles_commit.host and gitiles_commit.project and gitiles_commit.id:
            revision = gitiles_commit.id
        else:
            revision = "master"

    # Fetch gclient.
    with api.step.nest("fetch gclient"):
        depot_tools_path = api.path["start_dir"].join("depot_tools")
        with api.context(infra_steps=True):
            api.git.checkout(DEPOT_TOOLS_GIT, depot_tools_path)
    # Fetch goma-client
    with api.step.nest("fetch goma-client"):
        goma_client_path = api.path["start_dir"].join("goma")
        goma_src_path = goma_client_path.join("client")
        api.file.ensure_directory("makedirs goma", goma_client_path)

        with api.context(
            infra_steps=True,
            cwd=goma_client_path,
            env_prefixes={"PATH": [depot_tools_path]},
        ):
            api.step(
                "gclient config",
                [
                    "gclient",
                    "config",
                    "--name=client",
                    "--unmanaged",
                    "-v",
                    repository,
                ],
            )
            api.step(
                "gclient sync", ["gclient", "sync",],
            )

            with api.context(cwd=goma_src_path):
                api.git("checkout", revision, name="pin revision")
                revision = api.git.get_hash()
                api.step(
                    "gclient sync",
                    ["gclient", "sync", "-v", "--output-json", api.json.output(),],
                )

    with api.macos_sdk():
        with api.step.nest("build goma-client"):
            # Build goma
            build_target = "Release"
            build_dir = goma_src_path.join("out").join(build_target)

            # TODO(haowei), enable config file once that patch lands.
            gn_args = [
                "is_debug=false",
                'cpu_arch="x64"',
                "enable_revision_check=true",
                "use_link_time_optimization=true",
            ]

            with api.context(cwd=goma_src_path):
                api.gn(
                    "--root=%s" % goma_src_path,
                    "gen",
                    build_dir,
                    "--args=%s" % " ".join(gn_args),
                    name="gn gen",
                )
                api.ninja(
                    build_dir, [],
                )
        # Run basic tests
        api.python(
            name="tests",
            script=goma_src_path.join("build", "run_unittest.py"),
            args=[
                "--build-dir",
                goma_src_path.join("out"),
                "--target",
                build_target,
                "--non-stop",
            ],
        )

        # Create archive.
        api.python(
            name="archive",
            script=goma_src_path.join("build", "archive.py"),
            args=[
                "--platform",
                api.platform.name,
                "--build_dir",
                goma_src_path.join("out"),
                "--target_dir",
                build_target,
                "--dist_dir",
                api.path["tmp_base"],
            ],
        )

    # Upload to CIPD
    if not dry_run:
        pkg_dir = build_dir.join("goma-%s" % api.platform.name)
        pkg_file = api.path["tmp_base"].join("package.cipd")
        api.upload.cipd_package(
            GOMA_CLIENT_CIPD_PATH,
            pkg_dir,
            [api.upload.DirectoryPath(pkg_dir)],
            {"git_revision": revision},
            repository,
        )


def GenTests(api):
    yield api.test("default") + api.buildbucket.try_build(
        git_repo="https://fuchsia.googlesource.com/integration"
    )
    yield api.test("dry_run") + api.properties(
        dry_run=True
    ) + api.buildbucket.try_build(
        git_repo="https://fuchsia.googlesource.com/integration"
    )
    yield (
        api.test("default_with_buildset")
        + api.buildbucket.ci_build(
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/example",
            revision="a" * 40,
        )
    )
