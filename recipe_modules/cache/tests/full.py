# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import cache as cache_module
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    path as path_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cache: cache_module.API
    context: context_module.API
    path: path_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    path: path_module.TEST_API


def RunSteps(api: DEPS) -> None:
    with api.cache.guard(cache="example"):
        api.step("echo", ["echo", "hello"])

    # Reentrancy should be allowed.
    with api.cache.guard(cache="example"):
        with api.cache.guard(cache="example"):
            pass

    try:
        with api.cache.guard(cache="failing"):
            api.step.empty("failing step", status=api.step.FAILURE)
    except api.step.StepFailure:
        pass

    # It shouldn't be allowed to enter a cache context while cwd is set to the
    # cache's directory.
    with api.context(cwd=api.path.cache_dir / "cwd_cache"):
        try:
            with api.cache.guard(cache="cwd_cache"):
                assert False  # pragma: no cover
        except ValueError:
            pass


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("default")
        + api.path.exists(api.path.cache_dir.joinpath("example", ".GUARD_FILE"))
    )

    yield (
        api.test("error_while_purging", status="FAILURE")
        + api.step_data("echo", retcode=1)
        + api.step_data(
            "example cache corrupted; purging.move cache dir to cleanup", retcode=1
        )
        # If an error happens during cache purging, the build summary markdown
        # should still represent the original failure mode, not the purge
        # failure.
        + api.post_process(post_process.SummaryMarkdown, "Step('echo') (retcode: 1)")
    )
