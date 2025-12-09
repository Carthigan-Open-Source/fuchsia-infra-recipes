# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipe_modules.fuchsia.tree_status.tests.full import InputProperties

DEPS = [
    "fuchsia/tree_status",
    "recipe_engine/properties",
]

TREE_NAME = "fuchsia"

INLINE_PROPERTIES_PROTO = """
message InputProperties {
    bool check_for_collisions = 1;
}
"""

PROPERTIES = InputProperties


def RunSteps(api, props):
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


def GenTests(api):
    yield api.test("closed") + api.tree_status.get(state="CLOSED", tree_name=TREE_NAME)
    yield (
        api.test("collision", status="FAILURE")
        + api.properties(check_for_collisions=True)
        + api.tree_status.get(key=123, tree_name=TREE_NAME)
        + api.tree_status.get(
            key=124, tree_name=TREE_NAME, step_name="check for tree status collision"
        )
    )
