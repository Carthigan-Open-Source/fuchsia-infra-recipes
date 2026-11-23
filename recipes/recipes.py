# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for testing Recipes."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.recipe_testing import options as options_pb2
from PB.recipes.fuchsia.recipes import InputProperties

from RECIPE_MODULES.fuchsia import (
    cipd_ensure as cipd_ensure_module,
    git_checkout as git_checkout_module,
    python3 as python3_module,
    raw_result as raw_result_module,
    recipe_testing as recipe_testing_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    defer as defer_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd_ensure: cipd_ensure_module.API
    context: context_module.API
    defer: defer_module.API
    git_checkout: git_checkout_module.API
    python3: python3_module.API
    raw_result: raw_result_module.API
    recipe_testing: recipe_testing_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    properties: properties_module.TEST_API
    recipe_testing: recipe_testing_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    """Run tests for recipes."""
    recipes_path, _ = api.git_checkout(props.remote)

    deferred = []
    deferred.append(
        api.defer(
            api.recipe_testing.run_lint,
            recipes_path,
            allowlist=r"^(graphlib|shlex)$",
        )
    )
    deferred.append(api.defer(api.recipe_testing.run_unit_tests, recipes_path))
    deferred.append(api.defer(run_script_tests, api, recipes_path))
    api.defer.collect(deferred)

    if not props.unittest_only:
        api.recipe_testing.run_tests(recipes_path, opts=props.recipe_testing_options)


def run_script_tests(api: DEPS, recipes_path: config_types.Path) -> None:
    """Run Python unit tests for helper scripts."""
    with api.step.nest("script unit tests"):
        # cleanup_deps_test's TestRoundTrip shells out to ruff via shutil.which("ruff").
        ruff_path = api.cipd_ensure(
            recipes_path / "shac.ensure",
            "fuchsia/third_party/ruff/${platform}",
        )
        with api.context(cwd=recipes_path, env_prefixes={"PATH": [ruff_path.parent]}):
            api.python3(
                "unittest",
                ["-m", "unittest", "discover", "-s", "scripts", "-p", "*_test.py"],
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def test(
        name: str,
        status: str = "SUCCESS",
        run_tests: bool = True,
        projects: Sequence[options_pb2.Project] = (),
        **props: Any,
    ) -> recipe_test_api.TestData:
        ret = (
            api.test(name, status=status)
            + api.buildbucket.try_build(
                project="fuchsia",
                git_repo="https://fuchsia.googlesource.com/infra/recipes",
            )
            + api.properties(
                InputProperties(
                    remote="https://fuchsia.googlesource.com/infra/recipes",
                    **props,
                )
            )
        )

        if projects:
            ret += api.recipe_testing.options(projects=projects)

        if run_tests:
            ret += api.recipe_testing.commit_queue_config_data(
                "fuchsia", config_name=projects[0].cq_config_name
            ) + api.recipe_testing.affected_recipes_data(["none"])
        return ret

    yield (
        test(
            "cq_try",
            projects=(
                api.recipe_testing.project(
                    cq_config_name="alternate-commit-queue.cfg",
                ),
            ),
        )
        + api.recipe_testing.build_data(
            "fuchsia/try/core.x64-debug", "fuchsia", skip=True
        )
        + api.recipe_testing.build_data(
            "fuchsia/try/core.arm64-debug", "fuchsia", skip=True
        )
        + api.recipe_testing.build_data(
            "fuchsia/try/cobalt-x64-linux", "cobalt", skip=True
        )
    )

    yield (
        test(
            "cq_try_restricted",
            projects=(
                api.recipe_testing.project(
                    include_unrestricted=False,
                    include_restricted=True,
                    cq_config_name="alternate-commit-queue.cfg",
                ),
            ),
        )
        + api.recipe_testing.build_data("fuchsia/try/secret-tryjob", "docs", skip=True)
    )
