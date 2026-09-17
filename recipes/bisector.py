# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Bisect build failures without storing state."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb
from PB.recipes.fuchsia.bisector import InputProperties

from RECIPE_MODULES.fuchsia import (
    bisector as bisector_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bisector: bisector_module.API
    raw_result: raw_result_module.API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb.RawResult | None:
    return api.bisector(props.bisector_options)


def GenTests(
    api: recipe_test_api.RecipeTestApi,
) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic") + api.post_process(post_process.DropExpectation)
