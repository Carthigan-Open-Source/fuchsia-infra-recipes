# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gerrit as gerrit_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
    roller_configurator as roller_configurator_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    path as path_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    gerrit: gerrit_module.API
    git_checkout: git_checkout_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    roller_configurator: roller_configurator_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    path: path_module.TEST_API


@wrap_run_steps
def RunSteps(api: DEPS) -> None:
    # Checkout triggering repository
    remote, _ = api.gerrit.resolve_change(api.buildbucket.build.input.gerrit_changes[0])
    triggering_repo_dir, _ = api.git_checkout(remote)

    # Run roller-configurator validator to get JSON output
    path_to_roller_config = triggering_repo_dir / "rollers.textproto"
    if not api.path.exists(path_to_roller_config):
        return
    api.roller_configurator.validate(path_to_roller_config)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test(
            "successful_validation",
            tryjob=True,
            project="fuchsia",
            git_repo="https://fuchsia.googlesource.com/fuchsia",
        )
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-fuchsia", "rollers.textproto")
        )
    )

    yield (
        api.buildbucket_util.test(
            "unsuccessful_validation",
            tryjob=True,
            project="fuchsia",
            git_repo="https://fuchsia.googlesource.com/fuchsia",
        )
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-fuchsia", "rollers.textproto")
        )
    )

    yield (
        api.buildbucket_util.test(
            "rollers_textproto_missing",
            tryjob=True,
            project="fuchsia",
            git_repo="https://fuchsia.googlesource.com/fuchsia",
        )
        + api.post_process(post_process.DoesNotRun, "validate")
        + api.post_process(post_process.DropExpectation)
    )
