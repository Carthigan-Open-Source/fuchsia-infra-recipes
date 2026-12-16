# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.tree_status.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import tree_status as tree_status_module
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    tree_status: tree_status_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    tree_status: tree_status_module.TEST_API


TREE_NAME = "fuchsia"

INLINE_PROPERTIES_PROTO = """
message InputProperties {
    bool check_for_collisions = 1;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    status = api.tree_status.get(tree_name=TREE_NAME)
    status.open  # noqa: B018

    last_status = None
    if props.check_for_collisions:
        last_status = status

    api.tree_status.update(
        message="Tree is closed.",
        last_status=last_status,
        state="CLOSED",
        tree_name=TREE_NAME,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("closed") + api.tree_status.get(state="CLOSED", tree_name=TREE_NAME)
    yield (
        api.test("collision", status="FAILURE")
        + api.properties(InputProperties(check_for_collisions=True))
        + api.tree_status.get(key=123, tree_name=TREE_NAME)
        + api.tree_status.get(
            key=124, tree_name=TREE_NAME, step_name="check for tree status collision"
        )
    )
