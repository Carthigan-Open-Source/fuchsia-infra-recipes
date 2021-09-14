# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/status_check",
    "fuchsia/tree_status",
]

HOSTNAME = "fuchsia-stem-status.appspot.com"


def RunSteps(api):
    status = api.tree_status.get(hostname=HOSTNAME)
    status.open  # pylint: disable=pointless-statement
    api.tree_status.close_tree(
        hostname=HOSTNAME, password="pa$$word", message="Tree is closed."
    )


def GenTests(api):
    yield api.status_check.test("basic")
    yield (api.status_check.test("closed") + api.tree_status.get("closed"))
