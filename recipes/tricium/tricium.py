# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running Tricium analyzers."""

from __future__ import annotations

import functools
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipes.fuchsia.tricium.tricium import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    git as git_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
    tricium_analyze as tricium_analyze_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    context as context_module,
    json as json_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    cipd: cipd_module.API
    context: context_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    json: json_module.API
    path: path_module.API
    platform: platform_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    tricium_analyze: tricium_analyze_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    git: git_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties

# We'll skip running checks on any files for which this git attribute is
# explicitly unset. We *will* run checks on all files for which this attribute
# is unspecified, or explicitly set.
TRICIUM_GIT_ATTR = "tricium"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    project_name = api.buildbucket.build.input.gerrit_changes[0].project

    # TODO(olivernewman): This is basically `if fuchsia.git: ... else: ...`
    # Ideally we should split out separate recipes for fuchsia.git and
    # non-fuchsia.git, but with Tricium being deprecated it's not worth
    # migrating as this recipe will need to be deleted soon.
    if props.fint_params_path:
        checkout = api.checkout.fuchsia_with_options(
            manifest=props.manifest,
            remote=props.remote,
            # Tricium should always be triggered on CLs that affect projects in
            # the checkout, so we shouldn't ignore patch failures from any CLs.
            allow_skip_patch_projects=(),
            use_incremental_cache=props.incremental_build,
        )
        project_dir = api.path.cast_to_path(checkout.project(project_name)["path"])

        if props.analyses:
            api.tricium_analyze.build_results = api.build.with_options(
                checkout=checkout,
                fint_params_path=props.fint_params_path,
                incremental=props.incremental_build,
            )
        api.tricium_analyze.suggest_fx = True
        api.tricium_analyze.checkout = checkout

    else:
        project_dir, _ = api.git_checkout(props.remote)
        if props.cipd_packages:
            with api.step.nest("ensure_packages"), api.context(infra_steps=True):
                cipd_dir = api.path.mkdtemp("cipd")
                pkgs = api.cipd.EnsureFile()
                for package in props.cipd_packages:
                    pkgs.add_package(
                        package.name, package.version, subdir=package.subdir
                    )
                api.cipd.ensure(cipd_dir, pkgs)
                platform = "%s-%s" % (
                    api.platform.name.replace("win", "windows"),
                    {
                        "intel": {
                            32: "386",
                            # Note that this is different from the CIPD norm (this is how
                            # //prebuilt/third_party is laid out).
                            64: "x64",
                        },
                        "arm": {32: "armv6", 64: "arm64"},
                    }[api.platform.arch][api.platform.bits],
                )
                # Only these tools are being downloaded from CIPD, so directly set the
                # paths if cipd_packages is defined.
                api.tricium_analyze.go = cipd_dir.joinpath("go", platform, "bin", "go")
                api.tricium_analyze.gofmt = cipd_dir.joinpath(
                    "go", platform, "bin", "gofmt"
                )

    api.tricium_analyze.check_commit_message()

    with api.context(cwd=project_dir):
        paths = api.git.get_changed_files(
            "get changed files",
        )
        with api.step.nest("filter tricium-disabled files"):
            paths = filter_by_git_attrs(api, paths)

        api.tricium_analyze(
            paths,
            enabled_analyzers=props.analyses,
            enabled_luci_analyzers=props.luci_analyzers,
        )


def filter_by_git_attrs(api: DEPS, paths: Sequence[str]) -> list[str]:
    """Remove files that have Tricium disabled by a git attribute."""
    filtered_files = []
    # Process long lists of files in chunks to avoid exceeding command length
    # limits. Arbitrarily chosen chunk size that's likely to not exceed the
    # limit.
    chunk_size = 100
    for i in range(0, len(paths), chunk_size):
        chunk = paths[i : i + chunk_size]
        mock_output = "\0".join(
            [f"{f}\x00{TRICIUM_GIT_ATTR}\x00unspecified" for f in chunk]
        )
        step = api.git(
            f"check git attributes for files {int(i)}-{int(i + len(chunk))}",
            "check-attr",
            # Separate records with nuls, to prevent ugly escaping of non-ASCII
            # filenames.
            "-z",
            TRICIUM_GIT_ATTR,
            "--",
            *chunk,
            stdout=api.raw_io.output_text(),
            # Use functools.partial instead of a lambda to avoid Pylint's
            # cell-var-from-loop warning.
            step_test_data=functools.partial(
                cast(
                    recipe_test_api.RecipeTestApi, api.raw_io.test_api
                ).stream_output_text,
                mock_output,
            ),
        )
        raw_records = step.stdout.strip("\0").split("\0")
        attr_statuses = [raw_records[i : i + 3] for i in range(0, len(raw_records), 3)]
        step.presentation.logs["file attributes"] = api.json.dumps(
            attr_statuses, indent=2
        ).splitlines()
        for filename, _, status in attr_statuses:
            if status != "unset":
                filtered_files.append(filename)

    return filtered_files


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    DIFF = """diff --git a/{0} b/{0}
index e684c1e..a76a10e 100644
--- a/{0}
+++ b/{0}
@@ -1,2 +1,4 @@
+  foo
+  bar
"""

    def changed_files_data(files: Sequence[str]) -> recipe_test_api.TestData:
        return api.git.get_changed_files("get changed files", files)

    def change_diff_data(filename: str) -> recipe_test_api.TestData:
        return api.step_data(
            f"analyze {filename}.get change diff",
            api.raw_io.stream_output_text(DIFF.format(filename)),
        )

    def formatted_diff_data(filename: str) -> recipe_test_api.TestData:
        return api.step_data(
            f"analyze {filename}.get formatted diff",
            api.raw_io.stream_output_text(DIFF.format(filename)),
        )

    def properties(
        cipd_packages: Sequence[Mapping[str, str]] = (),
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        defaults: dict[str, Any] = dict(
            manifest="flower",
            remote="https://fuchsia.googlesource.com/integration",
        )
        # Using CIPD packages implies that we don't need to do a build, and
        # vice versa.
        if cipd_packages:
            defaults["cipd_packages"] = cipd_packages
        else:
            defaults.update(fint_params_path="fint_params/tricium.textproto")
        defaults.update(kwargs)
        return api.properties(InputProperties(**defaults))

    yield (
        api.buildbucket_util.test("default", tryjob=True)
        + properties(
            analyses=["ClangTidy"],
            luci_analyzers=["Spellchecker"],
            incremental_build=True,
        )
    )

    yield (
        api.buildbucket_util.test("with_cipd_packages", tryjob=True)
        + properties(
            analyses=["GoFmt"],
            cipd_packages=[
                {
                    "name": "infra/3pp/tools/go/${platform}",
                    "version": "latest",
                    "subdir": "go",
                }
            ],
        )
        + changed_files_data(["BUILD.gn", "hello.go"])
        + change_diff_data("hello.go")
        + formatted_diff_data("hello.go")
    )

    yield (
        api.buildbucket_util.test("attribute_disable", tryjob=True)
        + properties(analyses=["ClangFormat"])
        + changed_files_data(["BUILD.gn", "hello.go"])
        + api.step_data(
            "filter tricium-disabled files.check git attributes for files 0-2",
            api.raw_io.stream_output_text(
                "BUILD.gn\0tricium\0unset\0hello.go\0tricium\0unspecified\0"
            ),
        )
    )

    # Skip the Fuchsia build when no build-dependent analyzers are enabled.
    yield (
        api.buildbucket_util.test("no_analyses", tryjob=True)
        + properties(analyses=[])
        + api.post_process(post_process.DoesNotRun, "build")
        + api.post_process(post_process.DropExpectation)
    )

    # Even if running one analysis fails, we should still run the other
    # analyses and write their results before failing the build.
    yield (
        api.buildbucket_util.test("one_analysis_fails", tryjob=True, status="FAILURE")
        + properties(analyses=["ClangTidy"])
        + changed_files_data(["hello.cc"])
        + api.step_data("analyze hello.cc.clang-tidy.clang-tidy-diff.py", retcode=2)
        + api.post_process(post_process.MustRun, "write results")
    )
