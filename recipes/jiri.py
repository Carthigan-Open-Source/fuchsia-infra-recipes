# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Jiri."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.jiri import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cipd_util as cipd_util_module,
    git_checkout as git_checkout_module,
    go as go_module,
    gsutil as gsutil_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    cipd_util: cipd_util_module.API
    context: context_module.API
    git_checkout: git_checkout_module.API
    go: go_module.API
    gsutil: gsutil_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    time: time_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

# The current list of platforms that we build for.
GO_OS_ARCH = (
    ("linux", "amd64"),
    ("linux", "arm64"),
    ("darwin", "amd64"),
    ("darwin", "arm64"),
)


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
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


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("ci")
        + api.buildbucket.ci_build(
            git_repo="https://fuchsia.googlesource.com/jiri",
            revision="c22471f4e3f842ae18dd9adec82ed9eb78ed1127",
        )
        + api.properties(
            InputProperties(
                remote="https://fuchsia.googlesource.com/jiri",
                publish=True,
            )
        )
    )
    yield (
        api.test("cq")
        + api.buildbucket.try_build(git_repo="https://fuchsia.googlesource.com/jiri")
        + api.properties(
            InputProperties(
                remote="https://fuchsia.googlesource.com/jiri",
            )
        )
    )
