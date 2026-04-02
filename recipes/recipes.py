# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for testing Recipes."""

from __future__ import annotations

from PB.recipes.fuchsia.recipes import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/git_checkout",
    "fuchsia/raw_result",
    "fuchsia/recipe_testing",
    "recipe_engine/buildbucket",
    "recipe_engine/defer",
    "recipe_engine/properties",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api, props):
    """Run tests for recipes."""
    recipes_path, _ = api.git_checkout(props.remote)

    deferred = []
    # TODO(olivernewman): Stop allowlisting pipes after it's no longer used by
    # gcc_toolchain.
    deferred.append(
        api.defer(
            api.recipe_testing.run_lint,
            recipes_path,
            allowlist=r"^(pipes|shlex)$",
        )
    )
    deferred.append(api.defer(api.recipe_testing.run_unit_tests, recipes_path))
    api.defer.collect(deferred)

    if not props.unittest_only:
        api.recipe_testing.run_tests(recipes_path, opts=props.recipe_testing_options)


def GenTests(api):
    def test(name, status="SUCCESS", run_tests=True, projects=(), **props):
        ret = (
            api.test(name, status=status)
            + api.buildbucket.try_build(
                project="fuchsia",
                git_repo="https://fuchsia.googlesource.com/infra/recipes",
            )
            + api.properties(
                manifest="manifest/minimal",
                remote="https://fuchsia.googlesource.com/infra/recipes",
                **props,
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
