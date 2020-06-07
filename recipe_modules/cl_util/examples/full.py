# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    "recipe_engine/properties",
    "recipe_engine/step",
    "fuchsia/cl_util",
]


PROPERTIES = {
    "dry_run": Property(
        kind=bool,
        default=False,
        help="Whether to dry-run (CQ+1 and abandon the change).",
    ),
}


def RunSteps(api, dry_run):
    api.cl_util.gerrit_host = "fuchsia-review.googlesource.com"
    api.cl_util.gerrit_project = "infra/test"
    resp = api.cl_util.create_cl(
        "create CL",
        subject="[infra] Very good code",
        file_edits=[("path/to/a.txt", "foo"), ("path/to/b.txt", "bar")],
    )
    change_num = resp["number"]
    api.cl_util.trigger_cq(
        "trigger CQ", change_num=change_num, wait=True, dry_run=dry_run
    )
    if dry_run:
        api.cl_util.abandon_cl("abandon CL", change_num=change_num)


def GenTests(api):
    create_cl_test_data = api.cl_util.create_cl(
        "create CL", test_data={"number": 123456}
    )
    yield api.test("successful_cq") + create_cl_test_data
    yield api.test("successful_dry_run") + create_cl_test_data + api.properties(
        dry_run=True
    )
    yield api.test("failed_cq") + create_cl_test_data + api.cl_util.trigger_cq(
        "trigger CQ", success=False
    )
