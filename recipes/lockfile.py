# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for checking lockfile integrity."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.lockfile import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    git as git_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    checkout: checkout_module.API
    context: context_module.API
    git: git_module.API
    jiri: jiri_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.with_options(
        manifest=props.manifest,
        remote=props.remote,
        project=props.project,
        fetch_packages=False,
    )

    for lockfile_script in props.lockfile_scripts:
        lockfile_script_path = checkout.root_dir / lockfile_script

        with api.context(cwd=checkout.root_dir):
            api.step(
                f"run {lockfile_script}",
                [lockfile_script_path, "--jiri", api.jiri.jiri],
            )

        # Assumes that the lockfile is in the same Jiri project as the lockfile
        # script.
        lockfile_script_dir = api.path.dirname(lockfile_script_path)
        assert isinstance(lockfile_script_dir, config_types.Path)
        with api.context(cwd=lockfile_script_dir):
            diff = api.git.diff().stdout.strip()

        if diff:
            limit = api.buildbucket_util.MAX_SUMMARY_SIZE - 400
            if len(diff) > limit:
                diff = diff[:limit]
                diff += "... (truncated)"
            raise api.step.StepFailure(
                f"Lockfiles are not properly updated. "
                f"Please run {lockfile_script} and resubmit your change. "
                f"Diff:\n\n```\n{diff}\n```"
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    default_properties = api.properties(
        InputProperties(
            project="integration",
            manifest="minimal",
            remote="https://fuchsia.googlesource.com/integration",
            lockfile_scripts=["foo/update-lockfiles.sh", "bar/update-lockfiles.sh"],
        )
    )

    yield (
        api.buildbucket_util.test("diff", status="FAILURE", tryjob=True)
        + default_properties
        + api.step_data(
            "git diff",
            # Generate a long diff to hit the truncation threshold.
            api.raw_io.stream_output_text("+ abcdef\n" * 1000),
        )
    )

    yield (
        api.buildbucket_util.test("no_diff", tryjob=True)
        + default_properties
        + api.step_data(
            "git diff",
            api.raw_io.stream_output_text(""),
        )
        + api.step_data(
            "git diff (2)",
            api.raw_io.stream_output_text(""),
        )
    )
