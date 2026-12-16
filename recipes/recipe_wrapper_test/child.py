# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""A helper recipe for integration-testing the recipe_wrapper tool.

Expected to be invoked locally as a luciexe sub-build by the parent.py
recipe. See parent.py for details.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.recipe_wrapper_test.child import InputProperties

from RECIPE_MODULES.fuchsia import raw_result as raw_result_module
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    if not props.recipe_wrapper_enabled:
        return RawResult(
            summary_markdown="checks failed: recipe_wrapper didn't forward "
            "the expected properties",
            status=common_pb2.FAILURE,
        )

    step = api.step.empty("recipe_wrapper passed all checks")
    # The parent recipe will check that this property is set.
    step.presentation.properties["output_property"] = "arbitrary-value"


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic") + api.properties(
        InputProperties(recipe_wrapper_enabled=True)
    )

    yield api.test("properties_missing", status="FAILURE")
