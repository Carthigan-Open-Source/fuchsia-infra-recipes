# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for voting Dependency_Satisfied +1 on CLs which has all their dependencies submitted."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.gerrit_dependency_satisfy import options
from PB.recipes.fuchsia.gerrit_dependency_satisfy import InputProperties

from RECIPE_MODULES.fuchsia import (
    gerrit_dependency_satisfy as gerrit_dependency_satisfy_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit_dependency_satisfy: gerrit_dependency_satisfy_module.API
    raw_result: raw_result_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    return api.gerrit_dependency_satisfy(
        opts=props.gerrit_dependency_satisfy_options,
        dry_run=props.dry_run,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("default")

    # A failed query fails the build even if the host recovers in a later
    # iteration, so the inaccessible host gets noticed.
    yield (
        api.test("inaccessible_host", status="INFRA_FAILURE")
        + api.properties(
            InputProperties(
                gerrit_dependency_satisfy_options=options.Options(
                    gerrit_hosts=["fuchsia-review.googlesource.com"],
                    repeat_duration_seconds=3,
                )
            )
        )
        + api.step_data("0.fuchsia.get changes", retcode=2)
        + api.post_process(post_process.MustRun, "1.fuchsia.get changes")
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"^Failed to query fuchsia-review\.googlesource\.com\n",
        )
        + api.post_process(post_process.DropExpectation)
    )
