# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_modules.fuchsia.subbuild.tests.full import InputProperties
from PB.recipe_modules.recipe_engine.led.properties import (
    InputProperties as LedInputProperties,
)

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    subbuild as subbuild_module,
)
from RECIPE_MODULES.recipe_engine import (
    json as json_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    step: step_module.API
    subbuild: subbuild_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    subbuild: subbuild_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    // The names of the builders to launch.
    repeated string builder_names = 1;

    // The extra properties to launch the subbuilds with.
    map<string, string> extra_properties = 2;

    // The experiments to enable on the subbuilds.
    repeated string experiments = 3;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    with api.step.nest("launch builds") as presentation:
        builds = api.subbuild.launch(
            props.builder_names,
            presentation,
            extra_properties=props.extra_properties,
            experiments=props.experiments,
        )
    with api.step.nest("collect builds", status="last") as presentation:
        builds = api.subbuild.collect([build.build_id for build in builds.values()])
        for build in builds.values():
            assert build.build_proto is not None
            if build.bot_died_pre_bbagent:
                presentation.properties["subbuild_bot_died_pre_bbagent"] = True
            if build.build_proto.status != common_pb2.SUCCESS:
                msg = f"build {build.build_id} failed"
                if build.build_proto.summary_markdown:
                    msg += f": {build.build_proto.summary_markdown}"
                raise api.step.StepFailure(msg)
            assert api.subbuild.get_property(
                build.build_proto, "test_orchestration_inputs_hash"
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    ci_subbuild1 = api.subbuild.ci_build_message(
        build_id=8945511751514863184,
        builder="builder-subbuild1",
        output_props={"test_orchestration_inputs_hash": "abc"},
        status="SUCCESS",
    )
    ci_subbuild2 = api.subbuild.ci_build_message(
        build_id=8945511751514863185,
        builder="builder-subbuild2",
        output_props={"test_orchestration_inputs_hash": "abc"},
        status="SUCCESS",
    )
    try_subbuild1 = api.subbuild.try_build_message(
        build_id=8945511751514863186,
        builder="builder-subbuild1",
        output_props={"test_orchestration_inputs_hash": "abc"},
        status="SUCCESS",
    )
    try_subbuild2 = api.subbuild.try_build_message(
        build_id=8945511751514863187,
        builder="builder-subbuild2",
        output_props={"test_orchestration_inputs_hash": "abc"},
        status="SUCCESS",
    )
    subbuild_missing_property = api.subbuild.try_build_message(
        build_id=8945511751514863187,
        builder="builder-subbuild2",
        output_props={},
        status="SUCCESS",
    )
    failed_subbuild = api.subbuild.try_build_message(
        build_id=8945511751514863187,
        builder="builder-subbuild2",
        status="FAILURE",
    )

    def properties(
        project: str | None = None,
        bucket: str | None = None,
        experiments: list[str] | None = None,
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        if project:
            assert bucket
        project = f"{project}/" if project else ""
        bucket = f"{bucket}/" if bucket else ""
        props = dict(
            builder_names=[
                f"{project}{bucket}builder-subbuild1",
                "builder-subbuild2",
            ],
            extra_properties={
                "parent_id": "parentid",
                # This should be passed through from the parent to the subbuild.
                "integration_base_revision": "abc123",
            },
            experiments=experiments,
        )
        props.update(**kwargs)
        return api.properties(InputProperties(**props))

    # Use different sets of options for different cases so we get coverage of
    # the logic to split the builder name without adding more tests.

    def ci_properties(**kwargs: Any) -> recipe_test_api.TestData:
        return properties(project="fuchsia", bucket="ci", **kwargs)

    def try_properties(**kwargs: Any) -> recipe_test_api.TestData:
        return properties(bucket="try", **kwargs)

    yield (
        api.buildbucket_util.test("launch_builds_ci")
        + ci_properties(experiments=["experiment1", "experiment2"])
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("missing_property", status="INFRA_FAILURE")
        + properties()
        + api.subbuild.child_build_steps(
            builds=[subbuild_missing_property],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_with_led_ci")
        + ci_properties(experiments=["experiment1"])
        + api.properties(
            **{
                "$recipe_engine/led": LedInputProperties(
                    led_run_id="led/user_example.com/abc123",
                ),
            }
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_with_led_cq", tryjob=True)
        + try_properties()
        + api.properties(
            **{
                "$recipe_engine/led": LedInputProperties(
                    led_run_id="led/user_example.com/abc123",
                ),
            }
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("failed_subbuild", tryjob=True, status="FAILURE")
        + properties()
        + api.subbuild.child_build_steps(
            builds=[failed_subbuild],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_use_shared_cache")
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.subbuild.mock_live_ci_zones(launch_step="launch builds", count=2)
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_use_shared_cache_tryjob", tryjob=True)
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_get_zones_failure",
            tryjob=True,
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            retcode=1,
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1 (2)",
            retcode=1,
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1 (3)",
            retcode=1,
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            retcode=1,
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2 (2)",
            retcode=1,
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2 (3)",
            retcode=1,
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_multi_zone", tryjob=True
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text("us-central1-a,us-central1-b\n"),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text("us-central1-a,us-central1-b\n"),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_many_zones_multi_cores",
            tryjob=True,
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output(
                {"config": {"dimensions": ["cores:32|44", "pool:luci.fuchsia.try"]}}
            ),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output(
                {"config": {"dimensions": ["cores:32|44", "pool:luci.fuchsia.try"]}}
            ),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text(
                "us-central1-a,us-central1-b,us-central1-c,us-east1-b,us-east1-c,us-east1-d\n"
            ),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text(
                "us-central1-a,us-central1-b,us-central1-c,us-east1-b,us-east1-c,us-east1-d\n"
            ),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_unknown_cores_many_zones",
            tryjob=True,
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            retcode=1,
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            retcode=1,
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text(
                "us-central1-a,us-central1-b,us-central1-c,us-east1-b,us-east1-c,us-east1-d\n"
            ),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text(
                "us-central1-a,us-central1-b,us-central1-c,us-east1-b,us-east1-c,us-east1-d\n"
            ),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_with_cache_key", tryjob=True
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
                "cache_key": "board=x64/product=core/variants=asan",
            }
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_quota_exceeded", tryjob=True
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.step_data(
            "launch builds.check SSD quota for us-central1",
            stdout=api.raw_io.output_text(
                api.json.dumps(
                    {
                        "quotas": [
                            {
                                "metric": "SSD_TOTAL_GB",
                                "limit": 10000.0,
                                "usage": 9950.0,
                            }
                        ]
                    }
                )
            ),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_multi_region_partial_quota",
            tryjob=True,
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text("us-central1-a,us-east1-b\n"),
        )
        + api.step_data(
            "launch builds.check SSD quota for us-central1",
            stdout=api.raw_io.output_text(
                api.json.dumps(
                    {
                        "quotas": [
                            {
                                "metric": "SSD_TOTAL_GB",
                                "limit": 100000.0,
                                "usage": 50000.0,
                            }
                        ]
                    }
                )
            ),
        )
        + api.step_data(
            "launch builds.check SSD quota for us-east1",
            stdout=api.raw_io.output_text(
                api.json.dumps(
                    {
                        "quotas": [
                            {
                                "metric": "SSD_TOTAL_GB",
                                "limit": 10000.0,
                                "usage": 9900.0,
                            }
                        ]
                    }
                )
            ),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text("us-central1-a,us-east1-b\n"),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_quota_query_failure",
            tryjob=True,
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.step_data(
            "launch builds.check SSD quota for us-central1",
            retcode=1,
            stdout=api.raw_io.output_text(""),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_quota_invalid_json",
            tryjob=True,
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.step_data(
            "launch builds.check SSD quota for us-central1",
            stdout=api.raw_io.output_text("INVALID_JSON_NON_PARSEABLE"),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_quota_metric_missing",
            tryjob=True,
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.step_data(
            "launch builds.check SSD quota for us-central1",
            stdout=api.raw_io.output_text(
                api.json.dumps(
                    {
                        "quotas": [
                            {
                                "metric": "CPUS",
                                "limit": 100.0,
                                "usage": 50.0,
                            }
                        ]
                    }
                )
            ),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_no_warm_zones",
            tryjob=True,
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text("\n"),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text("\n"),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_dev_tryjob",
            tryjob=True,
            bucket="global.dev.try",
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.step_data(
            "launch builds.check SSD quota for us-central1",
            stdout=api.raw_io.output_text(
                api.json.dumps(
                    {
                        "quotas": [
                            {
                                "metric": "SSD_TOTAL_GB",
                                "limit": 100000.0,
                                "usage": 50000.0,
                            }
                        ]
                    }
                )
            ),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text("us-central1-a\n"),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_use_shared_cache_single_zone")
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.subbuild.mock_live_ci_zones(
            zones=("us-central1-a",), launch_step="launch builds", count=2
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_use_shared_cache_multi_cores")
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output(
                {"config": {"dimensions": ["cores:32|44", "pool:luci.fuchsia.ci"]}}
            ),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output(
                {"config": {"dimensions": ["cores:32|44", "pool:luci.fuchsia.ci"]}}
            ),
        )
        + api.subbuild.mock_live_ci_zones(
            cores="32|44",
            zones=("us-central1-a",),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_multi_cores_multi_zone"
        )
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output(
                {"config": {"dimensions": ["cores:32|44", "pool:luci.fuchsia.ci"]}}
            ),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output(
                {"config": {"dimensions": ["cores:32|44", "pool:luci.fuchsia.ci"]}}
            ),
        )
        + api.subbuild.mock_live_ci_zones(
            cores="32|44",
            zones=("us-central1-a", "us-central1-b", "us-east1-b", "us-east1-c"),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_use_shared_cache_ci_quota_exceeded")
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.check SSD quota for us-central1",
            stdout=api.raw_io.output_text(
                api.json.dumps(
                    {
                        "quotas": [
                            {
                                "metric": "SSD_TOTAL_GB",
                                "limit": 10000.0,
                                "usage": 9980.0,
                            }
                        ]
                    }
                )
            ),
        )
        + api.subbuild.mock_live_ci_zones(
            zones=("us-central1-a",), launch_step="launch builds", count=2
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_ci_missing_builder_dims")
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output({"config": {}}),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output({"config": {}}),
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_ci_missing_pool")
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output({"config": {"dimensions": ["cores:32"]}}),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output({"config": {"dimensions": ["cores:32"]}}),
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_ci_missing_cores")
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output(
                {"config": {"dimensions": ["pool:luci.fuchsia.ci"]}}
            ),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output(
                {"config": {"dimensions": ["pool:luci.fuchsia.ci"]}}
            ),
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_ci_no_active_bots")
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.query live zones for luci.fuchsia.ci (32 cores)",
            stdout=api.json.output([]),
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_ci_circular_rotation",
            build_number=100,
        )
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.subbuild.mock_live_ci_zones(
            zones=("us-central1-a", "us-central1-b", "us-central1-c"),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_ci_circular_rotation_next_build",
            build_number=101,
        )
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.subbuild.mock_live_ci_zones(
            zones=("us-central1-a", "us-central1-b", "us-central1-c"),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_ci_circular_fallback_many_zones",
            build_number=100,
        )
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output(
                {"config": {"dimensions": ["cores:32|44", "pool:luci.fuchsia.ci"]}}
            ),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output(
                {"config": {"dimensions": ["cores:32|44", "pool:luci.fuchsia.ci"]}}
            ),
        )
        + api.subbuild.mock_live_ci_zones(
            cores="32|44",
            zones=(
                "us-central1-a",
                "us-central1-b",
                "us-central1-c",
                "us-east1-b",
                "us-east1-c",
                "us-east1-d",
            ),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_ci_filters_unsupported_zones"
        )
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output(
                {"config": {"dimensions": ["cores:32|44", "pool:luci.fuchsia.ci"]}}
            ),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output(
                {"config": {"dimensions": ["cores:32|44", "pool:luci.fuchsia.ci"]}}
            ),
        )
        + api.subbuild.mock_live_ci_zones(
            cores="32|44",
            zones=(
                "us-central1-a",
                "us-central1-f",
                "us-west1-a",
                "us-west1-b",
            ),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_ci_state_tracking_sequential"
        )
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.subbuild.mock_live_ci_zones(
            zones=("us-central1-a", "us-central1-b", "us-central1-c"),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.mock_previous_build(
            builder="builder-subbuild1",
            shared_cache_zone="us-central1-a",
            launch_step="launch builds",
        )
        + api.subbuild.mock_previous_build(
            builder="builder-subbuild2",
            shared_cache_zone="us-central1-b",
            launch_step="launch builds",
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_ci_state_tracking_wrap_around"
        )
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.subbuild.mock_live_ci_zones(
            zones=("us-central1-a", "us-central1-b", "us-central1-c"),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.mock_previous_build(
            builder="builder-subbuild1",
            shared_cache_zone="us-central1-c",
            launch_step="launch builds",
        )
        + api.subbuild.mock_previous_build(
            builder="builder-subbuild2",
            shared_cache_zone="us-central1-a",
            launch_step="launch builds",
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_ci_state_tracking_zone_unavailable"
        )
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.subbuild.mock_live_ci_zones(
            zones=("us-central1-a", "us-central1-c"),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.mock_previous_build(
            builder="builder-subbuild1",
            shared_cache_zone="us-central1-b",
            launch_step="launch builds",
        )
        + api.subbuild.mock_previous_build(
            builder="builder-subbuild2",
            shared_cache_zone="us-central1-d",
            launch_step="launch builds",
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_ci_state_tracking_search_failure"
        )
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.subbuild.mock_live_ci_zones(
            zones=("us-central1-a", "us-central1-b", "us-central1-c"),
            launch_step="launch builds",
            count=2,
        )
        + api.step_data(
            "launch builds.get previous build for builder-subbuild1",
            stdout=api.json.output(
                {"responses": [{"error": {"code": 13, "message": "internal error"}}]}
            ),
        )
        + api.step_data(
            "launch builds.get previous build for builder-subbuild2",
            stdout=api.json.output(
                {"responses": [{"error": {"code": 13, "message": "internal error"}}]}
            ),
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_ci_state_tracking_multiple_builds",
        )
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.subbuild.mock_live_ci_zones(
            zones=("us-central1-a", "us-central1-b", "us-central1-c"),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.mock_previous_builds(
            builder="builder-subbuild1",
            builds=[
                api.subbuild.ci_build_message(
                    builder="builder-subbuild1",
                    build_id=111,
                    input_props={},
                ),
                api.subbuild.ci_build_message(
                    builder="builder-subbuild1",
                    build_id=222,
                    input_props={"shared_cache_zone": "us-central1-a"},
                ),
            ],
            launch_step="launch builds",
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_use_shared_cache_compiler_size")
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output(
                {
                    "config": {
                        "dimensions": [
                            "compiler_size:default",
                            "pool:luci.fuchsia.dev.ci",
                        ]
                    }
                }
            ),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output(
                {
                    "config": {
                        "dimensions": [
                            "compiler_size:default",
                            "pool:luci.fuchsia.dev.ci",
                        ]
                    }
                }
            ),
        )
        + api.subbuild.mock_live_ci_zones(
            pool="luci.fuchsia.dev.ci",
            cores=None,
            compiler_size="default",
            zones=(
                "us-central1-a",
                "us-central1-b",
                "us-central1-c",
                "us-east1-b",
                "us-east1-c",
                "us-east1-d",
            ),
            launch_step="launch builds",
            count=2,
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("launch_builds_ci_compiler_size_no_active_bots")
        + ci_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output(
                {
                    "config": {
                        "dimensions": [
                            "compiler_size:default",
                            "pool:luci.fuchsia.dev.ci",
                        ]
                    }
                }
            ),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output(
                {
                    "config": {
                        "dimensions": [
                            "compiler_size:default",
                            "pool:luci.fuchsia.dev.ci",
                        ]
                    }
                }
            ),
        )
        + api.step_data(
            "launch builds.query live zones for luci.fuchsia.dev.ci (compiler_size=default)",
            stdout=api.json.output([]),
        )
        + api.subbuild.child_build_steps(
            builds=[ci_subbuild1, ci_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test(
            "launch_builds_use_shared_cache_tryjob_compiler_size_many_zones",
            tryjob=True,
        )
        + try_properties(
            extra_properties={
                "parent_id": "parentid",
                "integration_base_revision": "abc123",
                "use_shared_cache": "true",
            }
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild1",
            stdout=api.json.output(
                {
                    "config": {
                        "dimensions": [
                            "compiler_size:default",
                            "pool:luci.fuchsia.dev.try",
                        ]
                    }
                }
            ),
        )
        + api.step_data(
            "launch builds.get builder dimensions for builder-subbuild2",
            stdout=api.json.output(
                {
                    "config": {
                        "dimensions": [
                            "compiler_size:default",
                            "pool:luci.fuchsia.dev.try",
                        ]
                    }
                }
            ),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild1",
            stdout=api.raw_io.output_text(
                "us-central1-a,us-central1-b,us-central1-c,us-east1-b,us-east1-c,us-east1-d\n"
            ),
        )
        + api.step_data(
            "launch builds.get valid snapshot zones for builder-subbuild2",
            stdout=api.raw_io.output_text(
                "us-central1-a,us-central1-b,us-central1-c,us-east1-b,us-east1-c,us-east1-d\n"
            ),
        )
        + api.subbuild.child_build_steps(
            builds=[try_subbuild1, try_subbuild2],
            launch_step="launch builds",
            collect_step="collect builds",
        )
    )

    bot_died_subbuild = api.subbuild.ci_build_message(
        build_id=8945511751514863189,
        builder="builder-subbuild1",
        status="INFRA_FAILURE",
    )
    bot_died_subbuild.summary_markdown = "Task bot died."

    unended_subbuild = api.subbuild.ci_build_message(
        build_id=8945511751514863190,
        builder="builder-subbuild2",
        status="STARTED",
    )

    yield (
        api.buildbucket_util.test("collect_bot_died_pre_bbagent", status="FAILURE")
        + properties()
        + api.subbuild.child_build_steps(
            builds=[bot_died_subbuild, unended_subbuild],
            launch_step="launch builds",
            collect_step="collect builds",
        )
        + api.post_process(
            post_process.PropertyEquals,
            "subbuild_bot_died_pre_bbagent",
            True,
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"Task bot died\. \(before bbagent started; 0 steps executed\)",
        )
        + api.post_process(post_process.DropExpectation)
    )

    bot_died_post_bbagent_subbuild = api.subbuild.ci_build_message(
        build_id=8945511751514863191,
        builder="builder-subbuild1",
        status="INFRA_FAILURE",
        start_time=1527292218,
        summary_markdown="Task bot died.",
    )

    yield (
        api.buildbucket_util.test("collect_bot_died_post_bbagent", status="FAILURE")
        + properties(builder_names=["builder-subbuild1"])
        + api.subbuild.child_build_steps(
            builds=[bot_died_post_bbagent_subbuild],
            launch_step="launch builds",
            collect_step="collect builds",
        )
        + api.post_process(
            post_process.PropertiesDoNotContain,
            "subbuild_bot_died_pre_bbagent",
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "build 8945511751514863191 failed: Task bot died.",
        )
        + api.post_process(post_process.DropExpectation)
    )
