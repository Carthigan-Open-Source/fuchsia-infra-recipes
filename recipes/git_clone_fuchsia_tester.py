# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for testing git clone of fuchsia.git."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    gerrit as gerrit_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    gerrit: gerrit_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API


@wrap_run_steps
def RunSteps(api: DEPS) -> None:
    cmd: list[str | config_types.Path] = [api.resource("run.sh")]

    build_input = api.buildbucket.build.input
    if (
        build_input.gerrit_changes
        and build_input.gerrit_changes[0].project == "fuchsia"
    ):
        _, ref = api.gerrit.resolve_change(build_input.gerrit_changes[0])
        cmd.append(ref)
    elif build_input.gitiles_commit.project == "fuchsia":
        cmd.append(build_input.gitiles_commit.id)

    api.step("run script", cmd)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("ci")
        + api.buildbucket.ci_build(
            git_repo="https://fuchsia.googlesource.com/fuchsia",
            revision="deadbeef",
        )
        + api.post_process(
            post_process.StepCommandRE,
            "run script",
            [r".*/run\.sh", "deadbeef"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("try_fuchsia")
        + api.buildbucket.try_build(
            git_repo="https://fuchsia.googlesource.com/fuchsia",
            change_number=12345,
            patch_set=7,
        )
        + api.post_process(
            post_process.StepCommandRE,
            "run script",
            [r".*/run\.sh", "refs/changes/45/12345/7"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("try_recipes")
        + api.buildbucket.try_build(
            git_repo="https://fuchsia.googlesource.com/infra/recipes",
        )
        + api.post_process(
            post_process.StepCommandRE,
            "run script",
            [r".*/run\.sh"],
        )
        + api.post_process(post_process.DropExpectation)
    )
