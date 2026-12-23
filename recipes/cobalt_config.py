# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and testing cobalt-registry.

Uses Cobalt's cobaltb.py script to build the config_parser tool, then
runs it on Cobalt's `config` repo.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlparse

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipes.fuchsia.cobalt_config import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
    sso as sso_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    checkout: checkout_module.API
    context: context_module.API
    jiri: jiri_module.API
    path: path_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    sso: sso_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    # Check out the project from the specified manifest.
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest, remote=props.remote
    )

    with api.context(cwd=checkout.root_dir):
        cobalt_config_projects = api.jiri.project(
            ["cobalt-registry"],
            test_data=[
                {
                    "name": "cobalt-registry",
                    "path": str(checkout.root_dir / "cobalt-registry"),
                    "remote": "https://fuchsia.googlesource.com/cobalt-registry",
                },
                {
                    "name": "cobalt-registry",
                    "path": str(checkout.root_dir / "other/cobalt-registry"),
                    "remote": "https://not-fuchsia.googlesource.com/cobalt-registry",
                },
            ],
        ).json.output

    # Filter config repos based on input.
    changes = api.buildbucket.build.input.gerrit_changes
    if changes and changes[0].project == "cobalt-registry":
        cobalt_config_projects = [
            p
            for p in cobalt_config_projects
            if urlparse(api.sso.sso_to_https(p["remote"])).netloc
            == urlparse(changes[0].host).path.replace("-review", "")
        ]

    build_results = api.build.with_options(
        checkout=checkout, fint_params_path=props.fint_params_path
    )
    assert build_results is not None

    for cobalt_config_project in cobalt_config_projects:
        # Root of the config repo as checked out by the manifest.
        config_src_dir = api.path.cast_to_path(cobalt_config_project["path"])

        config_parser_bin = build_results.tool("config_parser")
        # Run config_parser on the config repo checkout.
        api.step(
            "check config",
            [
                config_parser_bin,
                "--output_file",
                checkout.root_dir / "new_config",
                "--config_dir",
                config_src_dir,
                "--allow_empty_output",
            ],
        )

        with api.context(cwd=config_src_dir):
            api.step("checkout parent", ["git", "checkout", "HEAD^"])

        api.step(
            "check parent config",
            [
                config_parser_bin,
                "--output_file",
                checkout.root_dir / "old_config",
                "--config_dir",
                config_src_dir,
                "--allow_empty_output",
                "--skip_validation",
            ],
        )

        commit_msg = ""
        with api.context(cwd=config_src_dir):
            api.step("checkout head", ["git", "checkout", "-"])
            commit_msg = api.step(
                "read commit message",
                ["git", "show", "-s", "--format=%b"],
                stdout=api.raw_io.output_text(),
            ).stdout

        ret = api.step(
            "validate change",
            [
                build_results.tool("config_change_validator"),
                "--old_registry",
                checkout.root_dir / "old_config",
                "--new_registry",
                checkout.root_dir / "new_config",
                "--commit_msg",
                commit_msg,
            ],
            ok_ret="any",
            stderr=api.raw_io.output_text(name="stderr", add_output_log=True),
        )
        if ret.retcode:
            ret.presentation.status = api.step.FAILURE
            stderr = (ret.stderr or "").strip() or f"exited with code {ret.retcode}"
            raise api.step.StepFailure(
                "`config_change_validator` failed:\n\n"
                + api.buildbucket_util.summary_message(
                    stderr,
                    truncation_message="(truncated, see stderr for full output)",
                )
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties() -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                remote="https://fuchsia.googlesource.com/manifest",
                manifest="config.manifest",
                fint_params_path="foo/cobalt_config.textproto",
            )
        )

    yield api.buildbucket_util.test("ci", repo="cobalt-registry") + properties()
    yield (
        api.buildbucket_util.test("cq_try", tryjob=True, repo="cobalt-registry")
        + properties()
    )
    yield (
        api.buildbucket_util.test(
            "cq_try_not_cobalt_config", tryjob=True, repo="cobalt"
        )
        + properties()
    )
    yield (
        api.buildbucket_util.test(
            "validate_change_failure",
            tryjob=True,
            repo="cobalt-registry",
            status="FAILURE",
        )
        + properties()
        + api.step_data(
            "validate change",
            retcode=1,
            stderr=api.raw_io.output_text(
                "the compiled registry changed, but the change asked for no change "
                "(COBALT_ASSERT_EQUAL_REGISTRY or --assert_equal). Changed:\n"
                "  fuchsia/devel_project metric error_occurred2 (id 2): meta_data\n"
            ),
        )
        + api.post_check(post_process.StatusFailure)
        + api.post_check(
            post_process.SummaryMarkdownRE,
            r"(?s)`config_change_validator` failed:.*the compiled registry changed.*"
            r"fuchsia/devel_project metric error_occurred2 \(id 2\): meta_data",
        )
        + api.post_process(post_process.DropExpectation)
    )
