# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# Must keep this file or else recipe engine complains that StatusApi has no
# test coverage.

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import builder_state as builder_state_module
from RECIPE_MODULES.recipe_engine import (
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    builder_state: builder_state_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    builder_state: builder_state_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS) -> None:
    with api.step.nest("nest"):
        state = api.builder_state.fetch_previous_state()
        api.builder_state.save(state)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.builder_state({"foo": "bar"}, prefix="nest")
        + api.post_process(post_process.MustRun, "nest.fetch previous build state")
        + api.post_process(
            post_process.PropertyMatchesCallable,
            "state",
            lambda check, value: check(json.loads(value) == {"foo": "bar"}),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("purge")
        + api.properties(**{"$fuchsia/builder_state": {"purge": True}})
        + api.post_process(
            post_process.DoesNotRun,
            "nest.fetch previous build state",
        )
        + api.post_process(
            post_process.PropertyMatchesCallable,
            "state",
            lambda check, value: check(json.loads(value) == {}),
        )
        + api.post_process(post_process.DropExpectation)
    )
