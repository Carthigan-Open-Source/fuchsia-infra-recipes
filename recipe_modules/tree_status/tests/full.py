# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/tree_status",
    "recipe_engine/properties",
]

HOSTNAME = "fuchsia-stem-status.appspot.com"
ADMIN_HOSTNAME = "fuchsia-status-adm.googleplex.com"

PROPERTIES = {
    "check_for_collisions": Property(default=False),
    "use_monorail": Property(default=False),
}


def RunSteps(api, check_for_collisions, use_monorail):
    status = api.tree_status.get(hostname=HOSTNAME)
    status.open  # pylint: disable=pointless-statement

    last_status = None
    if check_for_collisions:
        last_status = status

    api.tree_status.update(
        hostname=HOSTNAME,
        admin_hostname=ADMIN_HOSTNAME,
        message="Tree is closed.",
        last_status=last_status,
        state="CLOSED",
        monorail_id="1337" if use_monorail else None,
        issuetracker_id="1337" if not use_monorail else None,
    )


def GenTests(api):
    yield api.test("basic") + api.properties(use_monorail=True)
    yield api.test("closed") + api.tree_status.get(state="closed")
    yield (
        api.test("collision", status="FAILURE")
        + api.properties(check_for_collisions=True)
        + api.tree_status.get(key=123)
        + api.tree_status.get(key=124, step_name="check for tree status collision")
    )
