# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.chromium.org.luci.common.proto.gerrit import gerrit as gerrit_pb2

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/cl_util",
    "recipe_engine/properties",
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
    change_info = api.cl_util.create_cl(
        "create CL",
        subject="[infra] Very good code",
        file_edits=[("path/to/a.txt", "foo"), ("path/to/b.txt", "bar")],
    )
    api.cl_util.trigger_cq(
        "trigger CQ", change_num=change_info.number, wait=True, dry_run=dry_run
    )
    api.cl_util.collect_tryjobs(
        "collect tryjobs",
        change_num=change_info.number,
        patchset_num=change_info.revisions[change_info.current_revision].number,
        builders=["fuchsia/try/foo.x64-debug", "fuchsia/try/foo.arm64-debug"],
    )
    if dry_run:
        api.cl_util.abandon_cl("abandon CL", change_num=change_info.number)


def GenTests(api):
    create_cl_test_data = api.cl_util.create_cl(
        "create CL",
        test_data=gerrit_pb2.ChangeInfo(
            number=123456,
            current_revision="foo",
            revisions={"foo": gerrit_pb2.RevisionInfo(number=1)},
        ),
    )
    tryjobs = ["fuchsia/try/foo.x64-debug", "fuchsia/try/foo.arm64-debug"]
    collect_tryjobs_test_data = api.cl_util.collect_tryjobs(
        "collect tryjobs", builders=tryjobs
    )
    yield api.test("successful_cq") + create_cl_test_data + collect_tryjobs_test_data
    yield api.test("successful_dry_run") + create_cl_test_data + api.properties(
        dry_run=True
    ) + collect_tryjobs_test_data
    yield api.test("failed_cq") + create_cl_test_data + api.cl_util.trigger_cq(
        "trigger CQ", success=False
    )
    yield api.test("failed_tryjobs") + create_cl_test_data + api.cl_util.trigger_cq(
        "trigger CQ"
    ) + api.cl_util.collect_tryjobs(
        "collect tryjobs", builders=tryjobs, status="FAILURE"
    )
