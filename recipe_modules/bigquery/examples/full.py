# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/bigquery",
    "fuchsia/status_check",
    "recipe_engine/path",
]


def RunSteps(api):
    api.bigquery.project = "cloud-project"
    api.bigquery.query(
        "run query",
        "SELECT id FROM table",
        api.path["start_dir"].join("out.json"),
    )


def GenTests(api):
    yield api.status_check.test("basic")
