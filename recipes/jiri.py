# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Jiri."""

from __future__ import annotations

from PB.recipes.fuchsia.jiri import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cipd_util",
    "fuchsia/git_checkout",
    "fuchsia/go",
    "fuchsia/gsutil",
    "fuchsia/raw_result",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/time",
]

PROPERTIES = InputProperties

# The current list of platforms that we build for.
GO_OS_ARCH = (
    ("linux", "amd64"),
    ("linux", "arm64"),
    ("darwin", "amd64"),
    ("darwin", "arm64"),
)


@wrap_run_steps
def RunSteps(api, props):
    checkout_dir, revision = api.git_checkout(props.remote)

    staging_dir = api.path.mkdtemp("jiri")

    with api.context(cwd=checkout_dir, env_prefixes={"PATH": [api.go.go_bin]}):
        # Run all the tests.
        api.go.build(["./..."])
        api.go.test(["-v", "./..."])
        api.go.test(["-v", "-race", "./..."])

        for goos, goarch in GO_OS_ARCH:
            with api.context(env={"GOOS": goos, "GOARCH": goarch}):
                platform = f"{goos.replace('darwin', 'mac')}-{goarch}"

                with api.step.nest(platform):
                    args = [
                        "-o",
                        staging_dir / "jiri",
                    ]

                    if not api.buildbucket_util.is_dev_or_try:
                        build_time = api.time.utcnow().isoformat()
                        ldflags = " ".join(
                            [
                                f'-X "go.fuchsia.dev/jiri/version.GitCommit={revision}"',
                                f'-X "go.fuchsia.dev/jiri/version.BuildTime={build_time}"',
                            ]
                        )
                        args.extend(["-ldflags", ldflags])

                    args.append("./cmd/jiri")

                    # Build the package.
                    api.go.build(args)

                    if props.publish:
                        api.cipd_util.upload_package(
                            f"fuchsia/tools/jiri/{platform}",
                            staging_dir,
                            pkg_paths=[staging_dir / "jiri"],
                            search_tag={"git_revision": revision},
                            repository=props.remote,
                        )

                        api.gsutil.upload(
                            "fuchsia-build",
                            staging_dir / "jiri",
                            api.gsutil.join("jiri", f"{goos}-{goarch}", revision),
                            unauthenticated_url=True,
                            ok_ret=(0, 1),
                        )


def GenTests(api):
    yield (
        api.test("ci")
        + api.buildbucket.ci_build(
            git_repo="https://fuchsia.googlesource.com/jiri",
            revision="c22471f4e3f842ae18dd9adec82ed9eb78ed1127",
        )
        + api.properties(
            remote="https://fuchsia.googlesource.com/jiri",
            publish=True,
        )
    )
    yield (
        api.test("cq")
        + api.buildbucket.try_build(git_repo="https://fuchsia.googlesource.com/jiri")
        + api.properties(
            remote="https://fuchsia.googlesource.com/jiri",
        )
    )
