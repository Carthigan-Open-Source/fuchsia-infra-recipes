# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

from PB.recipe_modules.fuchsia.presubmit_util.options import DownstreamProject, Options

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/presubmit_util",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/properties",
]


PROPERTIES = {
    "downstream_projects": Property(
        kind=List(DownstreamProject),
        help="Downstream presubmits to trigger.",
    ),
    "use_file_edits": Property(
        kind=bool,
        default=False,
        help="Whether to add file_edits.",
    ),
    "use_gclient_override": Property(
        kind=bool,
        default=False,
        help="Whether to use gclient override.",
    ),
    "use_package_overrides": Property(
        kind=bool,
        default=False,
        help="Whether to use package overrides.",
    ),
}

TIMEOUT_SECS = 30 * 60


def RunSteps(
    api,
    downstream_projects,
    use_file_edits,
    use_gclient_override,
    use_package_overrides,
):
    api.presubmit_util.orchestrate(
        options=Options(
            downstream_projects=downstream_projects,
            timeout_secs=TIMEOUT_SECS,
        ),
        cl_subject="[infra] Very good code",
        file_edits=(
            [("path/to/a.txt", "foo"), ("path/to/b.txt", "bar")]
            if use_file_edits
            else []
        ),
        package_overrides={"package": "abcdef"} if use_package_overrides else None,
        gclient_variables={"override": "foobar"} if use_gclient_override else None,
    )


def GenTests(api):
    def downstream_project(
        name="foo_external_presubmit",
        gerrit_host="fuchsia-review.googlesource.com",
        gerrit_project="infra/test",
        ref="refs/heads/main",
        tryjobs=None,
        tryjobs_gerrit_host="alternate-review.googlesource.com",
        presubmit_status_gerrit_label="Verified",
        update_script=None,
        change_number=None,
        patchset_number=None,
    ):
        return DownstreamProject(
            name=name,
            gerrit_host=gerrit_host,
            gerrit_project=gerrit_project,
            ref=ref,
            tryjobs=tryjobs or [],
            tryjobs_gerrit_host=tryjobs_gerrit_host,
            presubmit_status_gerrit_label=presubmit_status_gerrit_label,
            update_script=update_script,
            change_number=change_number,
            patchset_number=patchset_number,
        )

    create_cl_test_data = api.presubmit_util.create_cl("foo_external_presubmit")
    tryjobs = ["fuchsia/try/foo.x64-debug", "fuchsia/try/foo.arm64-debug"]
    passed_tryjob_msgs = [
        api.buildbucket.try_build_message(
            project="fuchsia",
            bucket="try",
            builder="bar.x64-debug",
        ),
    ]
    failed_tryjob_msgs = [
        api.buildbucket.try_build_message(
            project="fuchsia",
            bucket="try",
            builder="bar.x64-debug",
            status="FAILURE",
        ),
    ]
    yield (
        api.test("gclient_override_with_explicit_tryjobs")
        + api.properties(
            use_gclient_override=True,
            use_file_edits=True,
            downstream_projects=[downstream_project(tryjobs=tryjobs)],
        )
        + create_cl_test_data
        + api.presubmit_util.trigger_tryjobs(
            "foo_external_presubmit",
            tryjob_msgs=passed_tryjob_msgs,
        )
        + api.presubmit_util.collect_tryjobs(
            "foo_external_presubmit",
            tryjob_msgs=passed_tryjob_msgs,
        )
    )
    yield (
        api.test("tryjobs_with_hardcoded_change_num_and_patchset_num")
        + api.properties(
            use_gclient_override=True,
            downstream_projects=[
                downstream_project(
                    tryjobs=tryjobs, change_number=123456, patchset_number=1
                )
            ],
        )
        + api.presubmit_util.trigger_tryjobs(
            "foo_external_presubmit",
            tryjob_msgs=passed_tryjob_msgs,
        )
        + api.presubmit_util.collect_tryjobs(
            "foo_external_presubmit",
            tryjob_msgs=passed_tryjob_msgs,
        )
    )
    yield (
        api.test("package_overrides_tryjobs")
        + create_cl_test_data
        + api.presubmit_util.trigger_tryjobs(
            "foo_external_presubmit",
            tryjob_msgs=passed_tryjob_msgs,
        )
        + api.presubmit_util.collect_tryjobs(
            "foo_external_presubmit",
            tryjob_msgs=passed_tryjob_msgs,
        )
        + api.properties(
            use_package_overrides=True,
            downstream_projects=[downstream_project(tryjobs=tryjobs)],
        )
    )
    yield (
        api.test("package_overrides_presubmit")
        + create_cl_test_data
        + api.presubmit_util.wait_for_presubmit("foo_external_presubmit")
        + api.properties(
            use_file_edits=True,
            use_package_overrides=True,
            downstream_projects=[downstream_project()],
        )
    )
    yield (
        api.test("failed_presubmit", status="FAILURE")
        + api.properties(
            use_file_edits=True,
            downstream_projects=[downstream_project()],
        )
        + create_cl_test_data
        + api.presubmit_util.wait_for_presubmit("foo_external_presubmit", success=False)
    )
    yield (
        api.test("presubmit_timeout", status="FAILURE")
        + api.properties(
            use_file_edits=True,
            downstream_projects=[downstream_project()],
        )
        + create_cl_test_data
        + api.presubmit_util.wait_for_presubmit(
            "foo_external_presubmit", success=False, times_out_after=TIMEOUT_SECS + 1
        )
    )
    yield (
        api.test("failed_tryjobs", status="FAILURE")
        + create_cl_test_data
        + api.properties(
            use_gclient_override=True,
            use_file_edits=True,
            downstream_projects=[downstream_project(tryjobs=tryjobs)],
        )
        + api.presubmit_util.trigger_tryjobs(
            "foo_external_presubmit",
            tryjob_msgs=failed_tryjob_msgs,
        )
        + api.presubmit_util.collect_tryjobs(
            "foo_external_presubmit", tryjob_msgs=failed_tryjob_msgs
        )
    )
    yield (
        api.test("multiple_presubmit_targets")
        + create_cl_test_data
        + api.presubmit_util.create_cl("bar_external_presubmit")
        + api.presubmit_util.wait_for_presubmit("bar_external_presubmit")
        + api.presubmit_util.wait_for_presubmit("foo_external_presubmit")
        + api.properties(
            use_file_edits=True,
            downstream_projects=[
                downstream_project(),
                downstream_project(
                    name="bar_external_presubmit",
                    tryjobs_gerrit_host="bar-review.googlesource.com",
                ),
            ],
        )
    )
    yield (
        api.test("project_with_update_script")
        + api.properties(
            downstream_projects=[downstream_project(update_script="update.sh")],
            roll_options=api.auto_roller.Options(
                remote="https://example.googlesource.com/foo", dry_run=True
            ),
            wait_for_presubmit=False,
        )
        + api.step_data(
            "trigger presubmits.foo_external_presubmit: run update_script.get change details",
            api.json.output(
                {
                    "_number": 456,
                    "current_revision": "abc",
                    "current_revision_number": 1,
                    "status": "NEW",
                }
            ),
        )
        + api.presubmit_util.wait_for_presubmit("foo_external_presubmit", success=True)
    )
