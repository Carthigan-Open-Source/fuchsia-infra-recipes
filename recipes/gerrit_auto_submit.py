# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for triggering CQ+2 on changes which meet submitability criteria and have opted in via Auto-Submit+1."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.gerrit_auto_submit import InputProperties

from RECIPE_MODULES.fuchsia import (
    gerrit_auto_submit as gerrit_auto_submit_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit_auto_submit: gerrit_auto_submit_module.API
    raw_result: raw_result_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    gerrit_auto_submit: gerrit_auto_submit_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    return api.gerrit_auto_submit(
        opts=props.gerrit_auto_submit_options,
        dry_run=props.dry_run,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("default")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cq_success()
    )
