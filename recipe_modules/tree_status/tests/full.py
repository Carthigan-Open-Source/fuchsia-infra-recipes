# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/status_check",
    "fuchsia/tree_status",
    "recipe_engine/properties",
]

HOSTNAME = "fuchsia-stem-status.appspot.com"

PROPERTIES = {
    "check_for_collisions": Property(default=False),
}


def RunSteps(api, check_for_collisions):
    status = api.tree_status.get(hostname=HOSTNAME)
    status.open  # pylint: disable=pointless-statement

    last_status = None
    if check_for_collisions:
        last_status = status

    api.tree_status.update(
        hostname=HOSTNAME,
        password="pa$$word",
        message="Tree is closed.",
        last_status=last_status,
        state="CLOSED",
        monorail_id="1337",
    )


def GenTests(api):
    yield api.status_check.test("basic")
    yield api.status_check.test("closed") + api.tree_status.get(state="closed")
    yield (
        api.status_check.test("collision", status="failure")
        + api.properties(check_for_collisions=True)
        + api.tree_status.get(key=123)
        + api.tree_status.get(key=124, step_name="check for tree status collision")
    )
