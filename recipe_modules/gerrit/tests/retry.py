# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import gerrit as gerrit_module
from RECIPE_MODULES.recipe_engine import buildbucket as buildbucket_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit: gerrit_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API


def RunSteps(api: DEPS) -> None:
    remote = "sso://fuchsia/fuchsia/config"
    host = api.gerrit.host_from_remote_url(remote)

    # 1. This step is configured with max_attempts=3.
    # In the test, we mock retcode=1 for the first attempt, causing a retry.
    api.gerrit.change_details(
        "get details",
        "some/project~12345",
        host=host,
        max_attempts=3,
    )

    # 2. This step uses the default max_attempts=1.
    # In the test, we mock retcode=1, which should cause immediate recipe
    # failure (INFRA_FAILURE).
    api.gerrit.restore_change("restore", "some/project~12345", host=host)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("retry_and_failure", status="INFRA_FAILURE")
        + api.buildbucket.try_build(
            project="manifest",
            git_repo="https://fuchsia.googlesource.com/manifest",
        )
        # Mock retcode=1 for the first execution of "get details".
        # The internal retry loop will catch this, sleep, and re-execute
        # "get details", which LUCI names "get details (2)".
        + api.step_data("get details", retcode=1)
        # Mock retcode=1 for "restore". With max_attempts=1, this raises
        # StepFailure and halts the recipe.
        + api.step_data("restore", retcode=1)
        # Verify that the retry step was actually executed by the recipe engine.
        + api.post_check(post_process.MustRun, "get details (2)")
        # Verify that the failing step was executed.
        + api.post_check(post_process.MustRun, "restore")
        + api.post_process(post_process.DropExpectation)
    )
