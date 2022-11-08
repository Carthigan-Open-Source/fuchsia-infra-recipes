# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/bqupload",
    "fuchsia/status_check",
]


def RunSteps(api):
    rows = [
        {
            "Name": "Name",
            "Value": 1,
        },
        {
            "Name": "Other Name",
            "Value": 2,
        },
    ]

    api.bqupload.insert(
        step_name="bqupload insert",
        project="gcloud_project",
        dataset="dataset",
        table="table",
        rows=rows,
        alert_emails=["foo@example.com", "bar@example.com"],
    )


def GenTests(api):
    yield api.status_check.test("basic")
