# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.presubmit_util.options import DownstreamProject, Options
from PB.recipe_modules.fuchsia.presubmit_util.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import presubmit_util as presubmit_util_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    presubmit_util: presubmit_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    json: json_module.TEST_API
    presubmit_util: presubmit_util_module.TEST_API
    properties: properties_module.TEST_API


INLINE_PROPERTIES_PROTO = """
import "recipe_modules/fuchsia/presubmit_util/options.proto";

message InputProperties {
    repeated recipe_modules.fuchsia.presubmit_util.DownstreamProject downstream_projects = 1;
    bool use_file_edits = 2;
    bool use_gclient_override = 3;
    bool use_package_overrides = 4;
    repeated string extra_downstream_tests = 5;
}
"""

PROPERTIES = InputProperties

TIMEOUT_SECS = 30 * 60


def RunSteps(api: DEPS, props: InputProperties) -> None:
    api.presubmit_util.orchestrate(
        options=Options(
            downstream_projects=props.downstream_projects,
            timeout_secs=TIMEOUT_SECS,
        ),
        cl_subject="[infra] Very good code",
        file_edits=(
            [("path/to/a.txt", "foo"), ("path/to/b.txt", "bar")]
            if props.use_file_edits
            else []
        ),
        package_overrides={"package": "abcdef"}
        if props.use_package_overrides
        else None,
        gclient_variables={"override": "foobar"}
        if props.use_gclient_override
        else None,
        extra_downstream_tests=props.extra_downstream_tests,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def downstream_project(
        name: str = "foo_external_presubmit",
        gerrit_host: str = "fuchsia-review.googlesource.com",
        gerrit_project: str = "infra/test",
        ref: str = "refs/heads/main",
        tryjobs: Sequence[str] | None = None,
        tryjobs_gerrit_host: str = "alternate-review.googlesource.com",
        presubmit_status_gerrit_label: str = "Verified",
        presubmit_trigger_label: str | None = None,
        update_script: str | None = None,
        change_number: int | None = None,
        patchset_number: int | None = None,
        include_sub_invs: bool | None = None,
        labels_to_set: Mapping[str, int] | None = None,
    ) -> DownstreamProject:
        kwargs: dict[str, Any] = {}
        if labels_to_set is not None:
            kwargs["labels_to_set"] = labels_to_set
        if presubmit_trigger_label is not None:
            kwargs["presubmit_trigger_label"] = presubmit_trigger_label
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
            include_sub_invs=include_sub_invs,
            **kwargs,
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
            InputProperties(
                use_gclient_override=True,
                use_file_edits=True,
                downstream_projects=[downstream_project(tryjobs=tryjobs)],
            )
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
            InputProperties(
                use_gclient_override=True,
                downstream_projects=[
                    downstream_project(
                        tryjobs=tryjobs, change_number=123456, patchset_number=1
                    )
                ],
            )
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
        api.test("extra_downstream_tests")
        + api.properties(
            InputProperties(
                use_gclient_override=True,
                extra_downstream_tests=["foo", "bar"],
                downstream_projects=[
                    downstream_project(
                        tryjobs=tryjobs, change_number=123456, patchset_number=1
                    )
                ],
            )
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
            InputProperties(
                use_package_overrides=True,
                downstream_projects=[downstream_project(tryjobs=tryjobs)],
            )
        )
    )
    yield (
        api.test("package_overrides_presubmit")
        + create_cl_test_data
        + api.presubmit_util.wait_for_presubmit("foo_external_presubmit")
        + api.properties(
            InputProperties(
                use_file_edits=True,
                use_package_overrides=True,
                downstream_projects=[downstream_project()],
            )
        )
    )
    yield (
        api.test("failed_presubmit", status="FAILURE")
        + api.properties(
            InputProperties(
                use_file_edits=True,
                downstream_projects=[downstream_project()],
            )
        )
        + create_cl_test_data
        + api.presubmit_util.wait_for_presubmit("foo_external_presubmit", success=False)
    )
    yield (
        api.test("presubmit_timeout", status="FAILURE")
        + api.properties(
            InputProperties(
                use_file_edits=True,
                downstream_projects=[downstream_project()],
            )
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
            InputProperties(
                use_gclient_override=True,
                use_file_edits=True,
                downstream_projects=[downstream_project(tryjobs=tryjobs)],
            )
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
            InputProperties(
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
    )
    yield (
        api.test("project_with_update_script")
        + api.properties(
            InputProperties(
                downstream_projects=[downstream_project(update_script="update.sh")],
            )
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
    yield (
        api.test("project_with_update_script_commit_queue_zero")
        + api.properties(
            InputProperties(
                downstream_projects=[
                    downstream_project(
                        update_script="update.sh",
                        labels_to_set={"Commit-Queue": 0},
                    )
                ],
            )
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
    )
    yield (
        api.test("project_with_update_script_trigger_label")
        + api.properties(
            InputProperties(
                downstream_projects=[
                    downstream_project(
                        update_script="update.sh",
                        presubmit_trigger_label="Test-Trigger",
                    )
                ],
            )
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
    yield (
        api.test("downstream_try_with_sub_invs")
        + api.properties(
            InputProperties(
                use_file_edits=True,
                downstream_projects=[
                    downstream_project(
                        name="foo_external_presubmit", include_sub_invs=True
                    )
                ],
            )
        )
        + api.buildbucket.try_build(
            project="fuchsia",
            bucket="try",
            builder="foo.x64-debug",
            change_number=123456,
            patch_set=1,
        )
        + api.presubmit_util.create_cl("foo_external_presubmit")
        + api.presubmit_util.wait_for_presubmit("foo_external_presubmit")
    )
    yield (
        api.test("downstream_ci_with_sub_invs")
        + api.properties(
            InputProperties(
                use_file_edits=True,
                downstream_projects=[
                    downstream_project(
                        name="foo_external_presubmit", include_sub_invs=True
                    )
                ],
            )
        )
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            builder="foo.x64-debug",
            build_number=123,
        )
        + api.presubmit_util.create_cl("foo_external_presubmit")
        + api.presubmit_util.wait_for_presubmit("foo_external_presubmit")
    )
    yield (
        api.test("commit_queue_zero")
        + api.properties(
            InputProperties(
                use_file_edits=True,
                downstream_projects=[
                    downstream_project(
                        labels_to_set={"Commit-Queue": 0},
                    )
                ],
            )
        )
        + create_cl_test_data
    )
