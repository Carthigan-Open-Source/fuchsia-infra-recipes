# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/presubmit_util",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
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
    api.presubmit_util.gerrit_host = "fuchsia-review.googlesource.com"
    api.presubmit_util.gerrit_project = "infra/test"
    api.presubmit_util.package_overrides(
        "format package overrides",
        packages_by_manifest={"manifest": ["package"]},
        cas_digest_by_package={"package": "abcdef"},
    )
    change_info = api.presubmit_util.create_cl(
        "create CL",
        subject="[infra] Very good code",
        file_edits=[("path/to/a.txt", "foo"), ("path/to/b.txt", "bar")],
        ref="refs/heads/main",
    )
    api.presubmit_util.trigger_cq(
        "trigger CQ", change_num=change_info["number"], wait=True, dry_run=dry_run
    )
    patchset_num = change_info["revisions"][change_info["current_revision"]]["number"]
    api.presubmit_util.collect_tryjobs(
        "collect tryjobs",
        change_num=change_info["number"],
        patchset_num=patchset_num,
        builders=["fuchsia/try/foo.x64-debug", "fuchsia/try/foo.arm64-debug"],
    )
    builds = api.presubmit_util.trigger_tryjobs(
        "trigger tryjobs",
        change_num=change_info["number"],
        patchset_num=patchset_num,
        builders=["fuchsia/try/bar.x64-debug"],
    )
    api.presubmit_util.collect_tryjobs(
        "collect explicit tryjobs",
        change_num=change_info["number"],
        patchset_num=patchset_num,
        build_ids=[b.id for b in builds],
    )
    if dry_run:
        api.presubmit_util.abandon_cl("abandon CL", change_num=change_info["number"])


def GenTests(api):
    create_cl_test_data = api.presubmit_util.create_cl(
        "create CL",
        test_data={
            "number": 123456,
            "current_revision": "foo",
            "revisions": {"foo": {"number": 1}},
        },
    )
    tryjobs = ["fuchsia/try/foo.x64-debug", "fuchsia/try/foo.arm64-debug"]
    collect_tryjobs_test_data = api.presubmit_util.collect_tryjobs(
        "collect tryjobs", builders=tryjobs
    )
    tryjob_msgs = [
        api.buildbucket.try_build_message(
            project="fuchsia",
            bucket="try",
            builder="bar.x64-debug",
        ),
    ]
    trigger_tryjobs_test_data = api.presubmit_util.trigger_tryjobs(
        "trigger tryjobs",
        tryjob_msgs=tryjob_msgs,
    )
    collect_explicit_tryjobs_test_data = api.presubmit_util.collect_tryjobs(
        "collect explicit tryjobs",
        tryjob_msgs=tryjob_msgs,
    )
    yield (
        api.status_check.test("successful_cq")
        + create_cl_test_data
        + trigger_tryjobs_test_data
        + collect_tryjobs_test_data
        + collect_explicit_tryjobs_test_data
    )
    yield (
        api.status_check.test("successful_dry_run")
        + create_cl_test_data
        + api.properties(dry_run=True)
        + collect_tryjobs_test_data
        + trigger_tryjobs_test_data
        + collect_explicit_tryjobs_test_data
    )
    yield (
        api.status_check.test("failed_cq", status="failure")
        + create_cl_test_data
        + api.presubmit_util.trigger_cq("trigger CQ", success=False)
    )
    yield (
        api.status_check.test("failed_tryjobs", status="failure")
        + create_cl_test_data
        + api.presubmit_util.trigger_cq("trigger CQ")
        + api.presubmit_util.collect_tryjobs(
            "collect tryjobs", builders=tryjobs, status="FAILURE"
        )
    )
    yield (
        api.status_check.test("missing_tryjob", status="infra_failure")
        + create_cl_test_data
    )
