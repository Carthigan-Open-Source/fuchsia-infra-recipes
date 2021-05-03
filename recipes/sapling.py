# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Entrypoint to Sapling bug filing automation.

Query for patchsets that failed exclusively on tryjobs from a specified LUCI
project, and attach the data to a Monorail bug for further human review.
"""

from PB.recipes.fuchsia.sapling import InputProperties

DEPS = [
    "fuchsia/bigquery",
    "fuchsia/status_check",
    "recipe_engine/path",
]

PROPERTIES = InputProperties

# TODO(fxbug.dev/75664): Insert original Sapling query here and parametrize it
# by date and LUCI project.
SAPLING_QUERY = ""


def RunSteps(api, props):
    query_output = api.path["start_dir"].join("sapling.json")
    api.bigquery.project = "fuchsia-infra"
    api.bigquery.query(
        "run sapling query",
        SAPLING_QUERY,
        query_output,
    )
    # TODO(fxbug.dev/75664): Move query data to Monorail bug.


def GenTests(api):
    yield api.status_check.test("basic")
