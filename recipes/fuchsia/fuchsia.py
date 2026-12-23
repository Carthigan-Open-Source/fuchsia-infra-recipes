# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""fuchsia.py - Builds and optionally tests Fuchsia.

# Execution overview

## Checkout + Build

This recipe triggers a child build which runs the fuchsia/build recipe.
That recipe checks out the source code and builds it. This recipe
retrieves the data required to orchestrate tests via CAS.

## Test

If configured to run tests, this recipe uses the test orchestration data to run tests.
That logic is in the testing recipe module. Under the hood, that module
triggers Swarming tasks that do the actual testing, waits for them, and
reports the results.

## External Tests

If configured to run external tests, this recipe invokes various tools to pass
build artifacts to external infrastructures, trigger tests, waits for them, and
reports the results.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import re
from collections.abc import Iterable, Iterator, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, cast

from google.protobuf import json_format, struct_pb2, timestamp_pb2

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builder_common as builder_common_pb2,
    builds_service as builds_service_pb2,
    common as common_pb2,
    step as step_pb2,
)
from PB.go.chromium.org.luci.resultdb.proto.v1 import (
    common as resultdb_common_pb2,
    invocation as invocation_pb2,
)
from PB.go.fuchsia.dev.fuchsia.tools.integration.fint.proto import (
    set_artifacts as fint_set_artifacts_pb2,
)
from PB.recipe_engine.result import RawResult
from PB.recipe_modules.recipe_engine.led.properties import (
    InputProperties as LedInputProperties,
)
from PB.recipes.fuchsia.fuchsia.build import InputProperties as SubbuildInputProperties
from PB.recipes.fuchsia.fuchsia.fuchsia import InputProperties
from PB.recipes.fuchsia.fuchsia.spec import Fuchsia

from RECIPE_MODULES.fuchsia import (
    artifacts as artifacts_module,
    autocorrelator as autocorrelator_module,
    bisector as bisector_module,
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    fxt as fxt_module,
    python3 as python3_module,
    raw_result as raw_result_module,
    recipe_testing as recipe_testing_module,
    reported_step as reported_step_module,
    subbuild as subbuild_module,
    swarming_retry as swarming_retry_module,
    test_filterer as test_filterer_module,
    testing as testing_module,
    testing_requests as testing_requests_module,
    testsharder as testsharder_module,
)
from RECIPE_MODULES.fuchsia.build.orchestration_inputs import TestOrchestrationInputs
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.fuchsia.swarming_retry.api import TaskTracker
from RECIPE_MODULES.fuchsia.testing.api import (
    EXONERATION_SUMMARY_PROPERTY,
    FuchsiaTestResults,
)
from RECIPE_MODULES.fuchsia.testsharder.api import Shard
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cv as cv_module,
    file as file_module,
    futures as futures_module,
    json as json_module,
    led as led_module,
    path as path_module,
    properties as properties_module,
    resultdb as resultdb_module,
    runtime as runtime_module,
    step as step_module,
    swarming as swarming_module,
    time as time_module,
)
from RECIPE_MODULES.recipe_engine.swarming.api import TaskRequest


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifacts: artifacts_module.API
    autocorrelator: autocorrelator_module.API
    bisector: bisector_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    cv: cv_module.API
    file: file_module.API
    futures: futures_module.API
    fxt: fxt_module.API
    json: json_module.API
    led: led_module.API
    path: path_module.API
    properties: properties_module.API
    python3: python3_module.API
    raw_result: raw_result_module.API
    recipe_testing: recipe_testing_module.API
    reported_step: reported_step_module.API
    resultdb: resultdb_module.API
    runtime: runtime_module.API
    step: step_module.API
    subbuild: subbuild_module.API
    swarming: swarming_module.API
    swarming_retry: swarming_retry_module.API
    test_filterer: test_filterer_module.API
    testing: testing_module.API
    testing_requests: testing_requests_module.API
    testsharder: testsharder_module.API
    time: time_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    autocorrelator: autocorrelator_module.TEST_API
    build: build_module.TEST_API
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    cv: cv_module.TEST_API
    file: file_module.TEST_API
    fxt: fxt_module.TEST_API
    properties: properties_module.TEST_API
    runtime: runtime_module.TEST_API
    subbuild: subbuild_module.TEST_API
    swarming: swarming_module.TEST_API
    swarming_retry: swarming_retry_module.TEST_API
    test_filterer: test_filterer_module.TEST_API
    testing: testing_module.TEST_API
    testsharder: testsharder_module.TEST_API


PROPERTIES = InputProperties

REUSED_SHARD_COUNT_PROPERTY = "reused_shard_count"
RERAN_TEST_COUNT_PROPERTY = "reran_test_count"
SHARD_TO_FAILED_TESTS_PROPERTY = "shard_to_failed_tests"
FAILED_TESTS_PROPERTY = "failed_test_names"
SHARDS_WITH_TEFMOCHECK_FAILURES_PROPERTY = "shards_with_tefmocheck_failures"
SHARDS_WITH_MASS_FAILURES_PROPERTY = "shards_with_mass_failures"
FAILURE_MODES_PROPERTY = "failure_modes"
TESTING_PROPERTY = "$fuchsia/testing"
RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY = "random_test_order_in_shards_seed"
RANDOM_TEST_ORDER_IN_SHARDS_FRACTION_PROPERTY = "random_test_order_in_shards_fraction"
RANDOM_SHARD_PARTITIONING_SEED_PROPERTY = "random_shard_partitioning_seed"
RANDOM_SHARD_PARTITIONING_FRACTION_PROPERTY = "random_shard_partitioning_fraction"

# How much to boost (numerically decrease) the Swarming priority of test tasks
# on presubmit retries that reuse build artifacts and only rerun previously
# failed shards. These tasks are few in number and are typically the last thing
# blocking a CL, so they should jump ahead of full test runs in the queue. This
# also reduces work overall: the retry that reuses the build races against a
# retry that redoes the build, and the sooner the former finishes, the less
# likely the latter is to get as far as launching its own test tasks. Test
# tasks default to priority 200 and swarming_retry boosts later attempts by one
# per attempt, so this needs to exceed the maximum number of attempts to keep
# these tasks ahead of ordinary task retries.
PRESUBMIT_RETRY_TEST_PRIORITY_BOOST = 50

# Swarming silently clamps priorities below 20 to 20 unless the caller has
# permission to create high-priority tasks, and rejects priorities below 1, so
# don't let the boost go past this.
MIN_BOOSTED_TEST_PRIORITY = 20


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    api.buildbucket_util.log_input_properties()

    spec = props.spec

    # At some stage BuildBucket stores properties as google.protobuf.Value,
    # which converts all numbers (including ints) to floats, which is
    # lossy, so we have to use a string properties and convert to int
    # internally.
    child_build_id = int(props.child_build_id) if props.child_build_id else None

    # Skip checking for a previous subbuild that can be used if a child_build_id is provided.
    if (
        child_build_id
        or not props.skip_building_fuchsia_on_cq_retry
        # If the build was launched with custom properties and was not launched
        # with led, it is probably because it was launched manually using
        # `bb add`. In that case, the person who launched it probably expects it
        # to do a full build and test.
        or (
            not has_unmodified_request_properties(api.buildbucket.build)
            and not api.buildbucket.build.infra.HasField("led")
        )
    ):
        return build_and_run_tests(api, spec, props, child_build_id)

    id_of_child_build_to_reuse, previous_build_id = get_reusable_child_build_id(api)
    if not id_of_child_build_to_reuse:
        return build_and_run_tests(api, spec, props, child_build_id)

    reused_child_build_future = api.futures.spawn(
        run_tests_on_previous_child_build_in_subbuild,
        api,
        id_of_child_build_to_reuse,
        props.skip_test_shards_on_cq_retry,
        props.only_run_previously_failed_tests,
        previous_build_id,
    )
    build_fuchsia_future = api.futures.spawn(
        build_and_run_tests,
        api,
        spec,
        props,
        None,
        "build and run tests with latest source code",
    )
    for future in api.futures.iwait(
        [reused_child_build_future, build_fuchsia_future], count=1
    ):
        if future == reused_child_build_future:
            output_build, all_tests_passed = reused_child_build_future.result()
            with api.step.nest("record CQ retry metrics") as presentation:
                if REUSED_SHARD_COUNT_PROPERTY in output_build.output.properties.keys():
                    presentation.properties[REUSED_SHARD_COUNT_PROPERTY] = (
                        output_build.output.properties[REUSED_SHARD_COUNT_PROPERTY]
                    )
                if RERAN_TEST_COUNT_PROPERTY in output_build.output.properties.keys():
                    presentation.properties[RERAN_TEST_COUNT_PROPERTY] = (
                        output_build.output.properties[RERAN_TEST_COUNT_PROPERTY]
                    )
            if all_tests_passed:
                build_fuchsia_future.cancel()
                with api.step.nest("all tests passed") as presentation:
                    presentation.properties["all_tests_passed_on_reused_subbuild"] = (
                        True
                    )
                    if (
                        exoneration_summary := get_exoneration_summary(output_build)
                    ) is not None:
                        presentation.properties[EXONERATION_SUMMARY_PROPERTY] = (
                            exoneration_summary
                        )
                    restrict_cv_reuse_for_active_exoneration(
                        api, get_active_exonerated_tests(output_build)
                    )
                build_url = f"https://ci.chromium.org/b/{output_build.id}"
                return RawResult(
                    summary_markdown=output_build.summary_markdown
                    + f"  \nTests ran on a reused build of Fuchsia. See test results here: [{output_build.id}]({build_url})",
                    status=common_pb2.SUCCESS,
                )
            else:
                api.futures.wait([build_fuchsia_future])
                return build_fuchsia_future.result()
        else:  # pragma: no cover
            # This cannot be covered by recipe testing due to the inability to
            # order future completion in test.
            reused_child_build_future.cancel()
            return build_fuchsia_future.result()


def get_reusable_child_build_id(api: DEPS) -> tuple[int, int] | tuple[None, None]:
    """
    Return the ids of the previous child build and previous build and that used the same patchset.

    A previous child build can be reused if this is a CQ retry
    (running the same builder on the same patchset). Return (None, None) if no
    reusable child build can be found or if this builder was run more than
    once on this patchset.
    """
    with api.step.nest("check if building fuchsia can be skipped") as presentation:
        previous_build = get_reusable_previous_build_on_same_patchset(api)
        if (
            not previous_build
            or "child_build_id" not in previous_build.output.properties.keys()
        ):
            return None, None
        id_of_potential_child_build_to_reuse = int(
            cast(str | int | float, previous_build.output.properties["child_build_id"])
        )
        potential_child_build_to_reuse = api.buildbucket.get(
            id_of_potential_child_build_to_reuse,
            fields=api.buildbucket.DEFAULT_FIELDS,
        )
        if (
            potential_child_build_to_reuse is None
            or potential_child_build_to_reuse.status != common_pb2.Status.SUCCESS
        ):
            return None, None
        presentation.properties["reused_subbuild"] = True
        presentation.properties["retried_build_id"] = str(previous_build.id)
        return id_of_potential_child_build_to_reuse, previous_build.id


def get_reusable_previous_build_on_same_patchset(api: DEPS) -> build_pb2.Build | None:
    """
    Return the previous build on the same patchset if there is only one previous build.

    Return None for the previous build if there is more than one previous build
    or if the previous build has modified request properties.
    """
    previous_builds = previous_runs_on_patchset(api)
    # If testing with led, use the oldest previous build if it has no modified request properties.
    if (
        api.led.launched_by_led
        and len(previous_builds) > 0
        and has_unmodified_request_properties(previous_builds[-1])
    ):  # pragma: no cover; this is only used for testing with led
        return previous_builds[-1]
    # To limit the scope to the most anticipated use case:
    # a CQ builder has a test failure due to a flake and rerunning the builder
    # on the same patchset should result in the previously failing test passing,
    # the first successful build of Fuchsia on this patchset will only be reused once.
    if len(previous_builds) != 1 or not has_unmodified_request_properties(
        previous_builds[0]
    ):
        return None
    return previous_builds[0]


def previous_runs_on_patchset(api: DEPS) -> list[build_pb2.Build]:
    if len(api.buildbucket.build.input.gerrit_changes) == 0:
        return []
    one_day_ago = timestamp_pb2.Timestamp()
    one_day_ago.FromDatetime(api.time.utcnow() - datetime.timedelta(days=1))
    ten_days_ago = timestamp_pb2.Timestamp()
    ten_days_ago.FromDatetime(api.time.utcnow() - datetime.timedelta(days=10))
    builds = api.buildbucket.search(
        builds_service_pb2.BuildPredicate(
            builder=builder_common_pb2.BuilderID(
                project=api.buildbucket.build.builder.project,
                bucket=api.buildbucket.build.builder.bucket.removesuffix(".shadow"),
                builder=api.buildbucket.build.builder.builder,
            ),
            gerrit_changes=api.buildbucket.build.input.gerrit_changes,
            # Extend the lookback period from 24 hours to 10 days if testing with led.
            create_time=common_pb2.TimeRange(
                start_time=ten_days_ago if api.led.launched_by_led else one_day_ago,
            ),
        ),
        fields=api.buildbucket.DEFAULT_FIELDS.union(
            {"infra.buildbucket.requested_properties"}
        ),
    )
    return [build for build in builds if build.id != api.buildbucket.build.id]


def has_unmodified_request_properties(build: build_pb2.Build) -> bool:
    """
    Return True if the given build only has request_properties where the keys
    are prefixed by `$recipe_engine/`.

    Unmodified request_properties are defined as request_properties that only
    have key, value pairs where the key is prefixed by `$recipe_engine/` as
    such properties are only provided by the CV/CQ system. The presence of any
    other request_properties is indicative of extra arguments in the request
    to create the buildbucket build. This happens when users run `bb add` with
    extra arguments. Such builds should not be reused because they may have
    non-default behavior that means they differ from how the builder normally
    behaves in presubmit.
    """
    prefix_to_ignore = "$recipe_engine/"
    for key in build.infra.buildbucket.requested_properties.keys():
        if not key.startswith(prefix_to_ignore):
            return False
    return True


def run_tests_on_previous_child_build_in_subbuild(
    api: DEPS,
    child_build_id: int,
    skip_test_shards_on_cq_retry: bool,
    only_run_previously_failed_tests: bool,
    previous_build_id: int,
) -> tuple[build_pb2.Build, bool]:
    with api.step.nest("run tests reusing previous child build") as presentation:
        builder_name = api.buildbucket.build.builder.builder
        extra_properties = json_format.MessageToDict(
            InputProperties(
                child_build_id=str(child_build_id),
                previous_build_id=str(previous_build_id),
                skip_building_fuchsia_on_cq_retry=True,
                skip_test_shards_on_cq_retry=skip_test_shards_on_cq_retry,
                only_run_previously_failed_tests=only_run_previously_failed_tests,
            ),
            preserving_proto_field_name=True,
        )
        # Forward $fuchsia/testing overrides (e.g. from led edits) to the
        # retry subbuild without exposing it via subbuild's global allowlist.
        if (testing_props := api.properties.thaw().get(TESTING_PROPERTY)) is not None:
            extra_properties[TESTING_PROPERTY] = testing_props
        builds = api.subbuild.launch(
            [builder_name],
            presentation,
            extra_properties=extra_properties,
            experiments=api.buildbucket.build.input.experiments,
            include_sub_invs=False,  # keep the results of the parent and child builds isolated
        )
        build_id = builds[builder_name].build_id
        builds = api.subbuild.collect([build_id])
        output_build = builds[build_id].build_proto
        assert output_build is not None
        all_tests_passed = output_build.status == common_pb2.SUCCESS
        if all_tests_passed:
            presentation.step_text = "All tests passed when reusing subbuild"
        else:
            # The overall build's result comes from the build with the latest
            # source code, so failing this step doesn't fail the build. But it
            # should be clear from the UI that this is why we're still waiting
            # on the other build.
            presentation.status = api.step.FAILURE
            presentation.step_text = (
                "Tests failed when reusing subbuild, "
                "falling back to build with latest source code"
            )
            presentation.step_summary_text = output_build.summary_markdown
        return output_build, all_tests_passed


def build_and_run_tests(
    api: DEPS,
    spec: Fuchsia,
    props: InputProperties,
    child_build_id: int | None,
    nested_message: str | None = None,
) -> RawResult | None:
    ctx = api.step.nest(nested_message) if nested_message else nullcontext()
    with ctx:
        return build_and_run_tests_impl(
            api,
            spec,
            props,
            child_build_id,
        )


def build_and_run_tests_impl(
    api: DEPS,
    spec: Fuchsia,
    props: InputProperties,
    child_build_id: int | None,
) -> RawResult | None:
    orchestrator_id = str(api.buildbucket.build.id)

    run_fxt_tests = any(
        [
            props.fxt_options.tap_projects,
            props.fxt_options.guitar_config,
            props.fxt_options.piper_presubmit,
        ]
    )

    use_local_build = bool(props.local_build_artifacts_cas_digest) or bool(
        props.build_dir_contents_cas_digest
    )

    if not spec.build.run_tests and not run_fxt_tests:
        raise api.step.InfraFailure(
            "if not running tests, use the fuchsia/build recipe directly"
        )

    # Configure context of uploaded artifacts for test task construction and to
    # get link to build artifacts.
    api.artifacts.gcs_bucket = spec.artifact_gcs_bucket
    api.artifacts.namespace = orchestrator_id

    # Use status="last" in case the buildbucket collect step experiences an
    # infra failure but we successfully retry it, in which case everything is
    # fine so we shouldn't surface the failure any higher.
    with api.step.nest("build", status="last") as presentation:
        child_input_properties = SubbuildInputProperties(
            parent_id=orchestrator_id,
            upload_namespace=orchestrator_id,
            # Set by the coverage.py recipe to be passed through to build.py.
            affected_tests_only=props.affected_tests_only,
            # Set by the coverage.py recipe to be passed through to build.py.
            coverage_collection=props.coverage_collection,
            # needs to be passed through to build.py
            use_shared_cache=props.use_shared_cache,
            cache_key=props.cache_key,
            shared_cache_source_disks=props.shared_cache_source_disks,
            shared_cache_snapshots_per_disk=props.shared_cache_snapshots_per_disk,
            shared_cache_read_only=props.shared_cache_read_only,
        )
        child_input_properties_dict = json_format.MessageToDict(
            child_input_properties, preserving_proto_field_name=True
        )
        # Propagate random_test_order_in_shards_seed to the subbuild if passed
        # as an input property to the orchestrator.
        if RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY in api.properties:
            child_input_properties_dict[RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY] = (
                api.properties[RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY]
            )
        # Propagate random_shard_partitioning_seed to the subbuild if passed
        # as an input property to the orchestrator.
        if RANDOM_SHARD_PARTITIONING_SEED_PROPERTY in api.properties:
            child_input_properties_dict[RANDOM_SHARD_PARTITIONING_SEED_PROPERTY] = (
                api.properties[RANDOM_SHARD_PARTITIONING_SEED_PROPERTY]
            )
        child_build = None
        child_props = {}
        if not use_local_build:
            child_build, child_props = run_build_steps(
                api,
                presentation,
                child_build_id,
                child_input_properties_dict,
            )

        sources_pb = None
        if (
            resultdb_sources := child_props.get(api.checkout.RESULTDB_SOURCES_PROPERTY)
        ) is not None:
            sources_pb = json_format.ParseDict(
                resultdb_sources, resultdb_common_pb2.Sources()
            )
            api.resultdb.update_invocation(
                step_name="set resultdb sources",
                source_spec=invocation_pb2.SourceSpec(sources=sources_pb),
                is_source_spec_final=True,
            )

        if child_props.get(api.build.NO_TESTS_TO_RUN_PROPERTY):
            # The subbuild only sets this property if the builder sets
            # `allow_no_tests`, so there's nothing to test and it's not a failure.
            assert child_build is not None
            return RawResult(
                summary_markdown=child_build.summary_markdown,
                status=common_pb2.SUCCESS,
            )

        skipped_because_unaffected = bool(child_props.get("skipped_because_unaffected"))
        affected_tests_no_work = bool(child_props.get("affected_tests_no_work"))
        if (
            skipped_because_unaffected
            or affected_tests_no_work
            and not api.recipe_testing.enabled
        ):
            # TODO(fxbug.dev/119485): Point to fuchsia.dev instead.
            message = (
                "Testing skipped because the change did not affect the build graph. "
                "To run all tests in spite of affected test analysis, see "
                "http://go/fxi-faq#how-do-i-skip-unaffected-test-analysis."
            )
            presentation.step_text = message
            presentation.properties["skipped_because_unaffected"] = (
                skipped_because_unaffected
            )
            presentation.properties["affected_tests_no_work"] = affected_tests_no_work
            return RawResult(summary_markdown=message, status=common_pb2.SUCCESS)

        # Present the link to the build artifacts uploaded by the child build.
        if api.artifacts.gcs_bucket and not use_local_build:
            # If child_build_id is provided, the namespace used for the
            # artifacts URL must be retrieved from the `upload_namespace` input
            # property of the child build.
            if child_build_id:
                api.artifacts.namespace = child_input_properties.upload_namespace
            presentation.links["build_artifacts"] = api.artifacts.cloud_storage_url()
            # Reset the artifacts namespace to the current orchestrator id if
            # changed above.
            api.artifacts.namespace = orchestrator_id

        orchestration_inputs: TestOrchestrationInputs | None = None
        orchestration_inputs_without_cl = None
        if use_local_build:
            # If using local build, run_tests is expected to be true. If not,
            # the build will fail.
            orchestration_inputs = run_with_prebuilt_artifacts(api, spec, props)
        elif spec.build.run_tests:
            assert child_build is not None
            (
                orchestration_inputs,
                orchestration_inputs_hash,
            ) = collect_test_orchestration_inputs(api, child_build, without_cl=False)
            if props.perfcompare:
                orchestration_inputs_without_cl, _ = collect_test_orchestration_inputs(
                    api, child_build, without_cl=True
                )

            # Copy to output properties so the coverage recipe can access it.
            presentation.properties[
                api.build.test_orchestration_inputs_property_name(False)
            ] = orchestration_inputs_hash

    build_only = bool(child_props.get("build_only", False))
    run_all_tests = bool(child_props.get("run_all_tests", False))
    no_test_exoneration = bool(child_props.get("no_test_exoneration", False))

    if build_only:
        return RawResult(
            summary_markdown=(
                "Build succeeded. Testing skipped because CL has a "
                "`Build-Only: true` footer."
            ),
            status=common_pb2.SUCCESS,
        )

    results_with_cl: list[FuchsiaTestResults] = []
    tasks_with_cl: list[TaskTracker] = []
    if spec.build.run_tests:
        assert orchestration_inputs is not None
        default_runs_per_shard = 5 if props.perfcompare else 1
        runs_per_shard = props.runs_per_shard or default_runs_per_shard
        try:
            with api.autocorrelator.context(
                ci_base_commit=str(
                    child_props.get(api.checkout.GOT_REVISION_PROPERTY) or ""
                ),
                ignore_failed_build=True,
                ignore_skipped_tests=True,
            ):
                results_with_cl, tasks_with_cl = run_test_steps(
                    api,
                    props,
                    orchestration_inputs,
                    spec,
                    runs_per_shard,
                    run_all_tests=run_all_tests,
                    resultdb_sources=sources_pb,
                    enable_exoneration=not no_test_exoneration,
                )
        except api.step.StepFailure as exc:
            if (
                spec.checkout.do_not_rebase_patch
                and api.buildbucket_util.is_tryjob
                and api.autocorrelator.AUTOCORRELATOR_HEADER not in exc.reason
            ):
                exc.reason += (
                    "\n\n*This builder does not rebase on top of HEAD, which may have "
                    "caused the above failure. If it looks unrelated to your CL, try "
                    "rebasing the CL and relaunching the builder.*"
                )
                raise exc
            raise exc

        if props.perfcompare and not use_local_build:
            assert orchestration_inputs_without_cl is not None
            with api.step.nest("test without CL"):
                results_without_cl, _ = run_test_steps(
                    api,
                    props,
                    orchestration_inputs_without_cl,
                    spec,
                    runs_per_shard,
                    run_all_tests=run_all_tests,
                )
        else:
            results_without_cl = None

        if results_with_cl:
            api.testing.display_performance_results(
                orchestration_inputs.perfcompare,
                results_without_cl,
                results_with_cl,
                runs_per_shard,
            )

            if props.run_ctf_fidl_coverage:
                compute_ctf_fidl_coverage(
                    api,
                    orchestration_inputs.fidl_coverage_tool,
                    orchestration_inputs.ctf_fidl_method_summary[0],
                    results_with_cl,
                )

    if run_fxt_tests:
        api.fxt.orchestrate_fxt_tests(
            bucket=api.artifacts.gcs_bucket,
            namespace=api.artifacts.namespace,
            package_overrides={},  # Not used for guitar based FXT
            options=props.fxt_options,
            guitar_test_filter_exprs=props.guitar_test_filter_exprs,
        )

    if spec.build.run_tests:
        return RawResult(
            summary_markdown=api.testing.passed_test_msg(
                results_with_cl, tasks=tasks_with_cl
            ),
            status=common_pb2.SUCCESS,
        )


def run_build_steps(
    api: DEPS,
    presentation: recipe_api.StepPresentation,
    child_build_id: int | None,
    child_input_properties: dict[str, Any],
) -> tuple[build_pb2.Build, dict[str, Any]]:
    base_builder = api.buildbucket.build.builder.builder
    builder_name = f"{base_builder}-subbuild"

    extra_fields = frozenset(
        {
            # We only care about these fields for the subbuild's top-level
            # "build" step, but unfortunately there's no way to create a
            # field mask that selects only steps with a certain name.
            "status_details",
            "steps.*.name",
            "steps.*.summary_markdown",
            "steps.*.logs.*.name",
            "steps.*.logs.*.view_url",
        }
    )
    child_build_to_reuse = None
    if child_build_id:
        child_build_to_reuse = api.buildbucket.get(
            child_build_id, fields=api.buildbucket.DEFAULT_FIELDS.union(extra_fields)
        )
    if (
        child_build_to_reuse is not None
        and child_build_to_reuse.status == common_pb2.Status.SUCCESS
    ):
        assert child_build_id is not None
        presentation.step_text = "Reusing child build instead of triggering"
        output_build = child_build_to_reuse
        build_url = f"https://ci.chromium.org/b/{int(child_build_id)}"
        presentation.links[builder_name] = build_url
    else:
        for attempt in range(2):
            ctx = (
                contextlib.nullcontext(presentation)
                if attempt == 0
                else api.step.nest("retry subbuild on infra failure")
            )
            with ctx as attempt_presentation:
                builds = api.subbuild.launch(
                    [builder_name],
                    attempt_presentation,
                    extra_properties=child_input_properties,
                    experiments=api.buildbucket.build.input.experiments,
                )
                build_id = builds[builder_name].build_id
                build_url = builds[builder_name].url
                assert build_url is not None
                if attempt > 0:
                    presentation.links[f"{builder_name} (retry)"] = build_url
                if not api.led.launched_by_led:
                    # Consumed by the performance test culprit finder
                    # (http://go/tq-culprit-finder).
                    presentation.properties["child_build_id"] = str(build_id)
                builds = api.subbuild.collect([build_id], extra_fields=extra_fields)
                subbuild_result = builds[build_id]
                output_build = subbuild_result.build_proto
                assert output_build is not None
                if subbuild_result.bot_died_pre_bbagent:
                    presentation.properties["subbuild_bot_died_pre_bbagent"] = True
                if (
                    output_build.status != common_pb2.INFRA_FAILURE
                    or api.runtime.in_global_shutdown
                    or output_build.status_details.HasField("timeout")
                ):
                    break

    # Copy various output properties from the child build to the parent so that
    # tools don't need to look up the child build in order to get these values.
    output_props = json_format.MessageToDict(output_build.output.properties)
    for prop in (
        # Emitted by fuchsia/build.py, and used by ManagedOS.
        "target_arch",
        api.artifacts.GCS_BUCKET_PROPERTY,
        api.build.FINT_PARAMS_PATH_PROPERTY,
        api.checkout.CHECKOUT_INFO_PROPERTY,
        api.checkout.GOT_REVISION_PROPERTY,
        api.checkout.REVISION_COUNT_PROPERTY,
        api.checkout.CACHED_REVISION_PROPERTY,
        # Used for fxbug.dev/132256.
        "rpl_files",
        # Used for querying builds that ran experiments.
        api.testing_requests.EXPERIMENT_SPECS_PROPERTY,
        api.testing_requests.ENABLED_EXPERIMENTS_PROPERTY,
        # Used for seeing zbi size changes between commits.
        api.build.ZBI_SIZE_PROPERTY,
        api.testing.TEST_CATEGORY_CAS_DIGEST_PROPERTY,
        RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY,
        RANDOM_TEST_ORDER_IN_SHARDS_FRACTION_PROPERTY,
        RANDOM_SHARD_PARTITIONING_SEED_PROPERTY,
        RANDOM_SHARD_PARTITIONING_FRACTION_PROPERTY,
        api.testsharder.TESTSHARDER_STATS_PROPERTY,
    ):
        if prop in output_props:
            presentation.properties[prop] = output_props[prop]

    if output_props.get(api.checkout.CACHED_REVISION_PROPERTY):
        presentation.step_text = "(cache hit)"
    else:
        presentation.step_text = "(cache miss)"

    # The subbuild attaches many useful logs to its top-level build step. Copy
    # them through so they're accessible from the parent build without needing
    # to click through to the subbuild.
    for s in output_build.steps:
        if s.name == api.build.BUILD_STEP_NAME:
            # Step links are not part of the build protocol and are instead
            # included in the step summary_markdown, so we extract them to show
            # them in the parent build.
            presentation.links.update(
                {
                    m.group("name"): m.group("url")
                    for m in re.finditer(
                        r"\*\s+\[(?P<name>[^\]]*)\]\((?P<url>[^)]*)\)",
                        s.summary_markdown,
                    )
                }
            )
            presentation.links.update({log.name: log.view_url for log in s.logs})

    if output_build.status != common_pb2.SUCCESS:
        presentation.properties["failed_to_build"] = True
        if output_build.status == common_pb2.CANCELED:
            presentation.status = "CANCELED"
            description = "was canceled"
            exception_type = recipe_api.CancelledBuild
        elif output_build.status == common_pb2.INFRA_FAILURE:
            exception_type = api.step.InfraFailure
            description = "raised infra failure"
        else:
            exception_type = api.step.StepFailure
            description = "failed"

        # Copy the child summary markdown into the parent summary markdown to
        # better propagate error messages. If the child summary is multiple lines,
        # start it on a new line.
        subbuild_summary = output_build.summary_markdown.strip()
        summary = f"[build]({build_url}) {description}"
        if subbuild_summary:
            summary += ":"
            # If the subbuild summary is already multiple lines, start it on a
            # new line. If it's one line, the final summary should also be one
            # line.
            summary += "\n\n" if "\n" in subbuild_summary else " "
            summary += subbuild_summary
        raise exception_type(summary)

    return output_build, output_props


def run_with_prebuilt_artifacts(
    api: DEPS, spec: Fuchsia, props: InputProperties
) -> TestOrchestrationInputs:
    checkout_root = api.path.mkdtemp("local_checkout")
    if props.build_dir_contents_cas_digest and props.local_build_artifacts_cas_digest:
        raise api.step.StepFailure(
            "only one of build_dir_contents_cas_digest or local_build_artifacts_cas_digest can be set"
        )

    if props.build_dir_contents_cas_digest:
        build_dir = checkout_root / "out/not-default"
        api.file.ensure_directory("ensure build dir", build_dir)
        api.cas_util.download(props.build_dir_contents_cas_digest, build_dir)
    else:
        build_dir = checkout_root / props.local_build_dir
        api.cas_util.download(props.local_build_artifacts_cas_digest, checkout_root)

    checkout = api.checkout.FuchsiaCheckoutResults(
        root_dir=checkout_root,
        project=spec.checkout.project,
        snapshot_file="",
        release_branch="",
        release_version="",
        remote=spec.checkout.remote,
        base_manifest_revision="",
    )

    assert spec.build.run_tests, "this builder doesn't run tests"
    buildbucket_build = api.buildbucket.build

    shards_json = build_dir / "shards.json"
    shards = []
    for s in api.file.read_json("read shards", shards_json):
        shard = api.testsharder.Shard.from_jsonish(s)
        if not shard.tests:  # pragma: no cover
            raise api.step.StepFailure(f"shard {shard.name} has no tests to run")
        shards.append(shard)

    shards_to_run = [s for s in shards if not s.should_skip]
    if not shards_to_run:  # pragma: no cover
        raise api.step.StepFailure("there are no shards to run")

    artifacts = fint_set_artifacts_pb2.SetArtifacts(
        metadata=shards_to_run[0].build_metadata,
    )
    build_results = api.build.build_results(
        build_dir=build_dir,
        checkout=checkout,
        gn_results=api.build.gn_results(build_dir, artifacts),
    )

    with api.step.nest("construct task requests"):
        task_requests = api.testing_requests.task_requests(
            shards_to_run,
            build_results,
            buildbucket_build,
            spec.test,
            use_local_build=True,
        )

    return api.build.test_orchestration_inputs_from_build_results(
        build_results,
        task_requests,
        shards,
        include_generated_sources=False,
    )


def filter_perf_tasks(
    api: DEPS, shards: list[Shard], tasks: list[TaskRequest]
) -> list[TaskRequest]:
    """Returns the tasks for perf shards."""
    perf_shard_names = {shard.name for shard in shards if shard.is_perf}
    kept_tasks = []
    skipped_task_names = []
    for task in tasks:
        if api.testing.shard_name_from_task(task.name) in perf_shard_names:
            kept_tasks.append(task)
        else:
            skipped_task_names.append(task.name)
    api.step.empty(
        "filter perf tests",
        step_text=f"running {len(kept_tasks)} of {len(tasks)} tasks",
        log_text=skipped_task_names,
        log_name="skipped tasks",
    )
    return kept_tasks


def run_test_steps(
    api: DEPS,
    props: InputProperties,
    orchestration_inputs: TestOrchestrationInputs,
    spec: Fuchsia,
    runs_per_shard: int,
    run_all_tests: bool = False,
    resultdb_sources: resultdb_common_pb2.Sources | None = None,
    enable_exoneration: bool = True,
) -> tuple[list[FuchsiaTestResults], list[TaskTracker]]:
    tryjob = api.buildbucket_util.is_tryjob

    should_skip_passed_test_shards = (
        props.child_build_id
        and props.skip_building_fuchsia_on_cq_retry
        and props.skip_test_shards_on_cq_retry
        and props.previous_build_id
    )

    previous_failed_test_shards = []
    previous_failed_tests = []
    shards_with_tefmocheck_failures: list[str] = []
    previous_build = None
    if should_skip_passed_test_shards:
        with api.step.nest("get previously failed test shards") as presentation:
            previous_build = api.buildbucket.get(int(props.previous_build_id))
            if previous_build:
                shard_to_failed_tests_map = get_shard_to_failed_tests_map(
                    previous_build
                )
                previous_failed_test_shards.extend(get_shards_to_rerun(previous_build))
                previous_failed_tests.extend(
                    get_failed_tests(shard_to_failed_tests_map)
                )
                shards_with_tefmocheck_failures = get_shards_with_tefmocheck_failures(
                    previous_build
                )
            presentation.properties[
                "previously_failed_shards_and_shards_with_tefmocheck_failures"
            ] = sorted(
                set(previous_failed_test_shards + shards_with_tefmocheck_failures)
            )
            if props.only_run_previously_failed_tests:
                presentation.properties["previously_failed_tests"] = sorted(
                    set(previous_failed_tests)
                )
    should_run_all_tests = run_all_tests
    shard_to_failed_tests_map = (
        get_shard_to_failed_tests_map(previous_build) if previous_build else {}
    )
    skipped_shards, filtered_tasks = api.test_filterer.generate_filtered_files(
        orchestration_inputs.test_filterer,
        orchestration_inputs.shards,
        orchestration_inputs.task_requests,
        has_reused_build_artifacts=props.skip_building_fuchsia_on_cq_retry,
        skip_previously_passed_test_shards=not should_run_all_tests
        and props.skip_test_shards_on_cq_retry,
        skip_previously_passed_tests=not should_run_all_tests
        and props.only_run_previously_failed_tests,
        shards_to_failed_tests_map=shard_to_failed_tests_map,
        shards_with_tefmocheck_failures=get_shards_with_tefmocheck_failures(
            previous_build
        )
        if previous_build
        else [],
        target_tests=list(props.target_tests),
    )
    # Boost the priority of test tasks on retries that only rerun previously
    # failed shards so they skip ahead in the queue (see
    # PRESUBMIT_RETRY_TEST_PRIORITY_BOOST). test_filterer returns every task
    # unfiltered if the previous build didn't record any failed tests, and we
    # don't want to boost a full test run.
    if (
        should_skip_passed_test_shards
        and shard_to_failed_tests_map
        and not should_run_all_tests
    ):
        filtered_tasks = [
            task.with_priority(
                max(
                    task.priority - PRESUBMIT_RETRY_TEST_PRIORITY_BOOST,
                    MIN_BOOSTED_TEST_PRIORITY,
                )
            )
            for task in filtered_tasks
        ]
    if props.perfcompare or props.perf_tests_only:
        filtered_tasks = filter_perf_tasks(
            api, orchestration_inputs.shards, filtered_tasks
        )
    orchestration_inputs.task_requests = filtered_tasks
    skipped_results = get_skipped_results_from_skipped_shards(
        api,
        skipped_shards,
    )
    if skipped_results:
        with api.step.nest("upload skipped test results") as presentation:
            for result in skipped_results:
                result.upload_to_resultdb(
                    orchestration_inputs, step_name=result.shard_name
                )

    use_local_build = bool(props.local_build_artifacts_cas_digest) or bool(
        props.build_dir_contents_cas_digest
    )

    # Whether uploading performance results to Catapult (Chromeperf) is enabled.
    upload_to_catapult = bool(
        # Normally only CI builds upload to Catapult. For the purpose of
        # testing uploads, we allow uploading from try builds, but only if
        # the uploads have appropriate names, to ensure that try build
        # results don't get accidentally mixed in with CI results.
        (
            not tryjob
            or (
                spec.test.catapult_dashboard_master
                in ("fuchsia.try", "turquoise-internal.integration.global.try")
                and spec.test.catapult_dashboard_bot.endswith("-chromeperf-upload-test")
            )
        )
        and not use_local_build
        # Don't upload results for bisector-launched builds because the
        # commits these builds are run on are out-of-order, which is not
        # supported. See https://fxbug.dev/445994940.
        and not api.bisector.enabled
        and spec.test.catapult_dashboard_master
        and spec.test.catapult_dashboard_bot
    )

    testing_tasks = api.testing.run_test_tasks(
        debug_symbol_url=api.artifacts.debug_symbol_url(),
        orchestration_inputs=orchestration_inputs,
        max_attempts=spec.test.max_attempts,
        runs_per_shard=runs_per_shard,
        retry_task_on_test_failure=spec.test.retry_task_on_test_failure,
        abort_early_if_failed=not props.coverage_collection,
        gcs_bucket=None if use_local_build else spec.artifact_gcs_bucket,
        upload_to_catapult=upload_to_catapult,
        resultdb_sources=resultdb_sources,
        enable_exoneration=enable_exoneration,
    )

    prior_exonerated_tests = (
        get_active_exonerated_tests(previous_build)
        if should_skip_passed_test_shards
        and previous_build
        and not should_run_all_tests
        and (
            skipped_shards
            or (props.only_run_previously_failed_tests and shard_to_failed_tests_map)
        )
        else []
    )
    # Read summary_if_skipped rather than shard.tests: test_filterer removes
    # re-executed tests from summary_if_skipped while leaving shard.tests unfiltered.
    skipped_shard_tests = {
        t["name"]
        for shard in skipped_shards
        for t in ((shard.summary_if_skipped or {}).get("tests") or ())
        if t.get("name")
    }

    testing_metrics = api.testing.testing_metrics(
        testing_tasks,
        prior_exonerated_tests=prior_exonerated_tests,
        skipped_shard_tests=skipped_shard_tests,
    )

    # Expose these so tools can be used to re-run these failed tests/shards.
    with api.step.nest("record failed shard test metrics") as presentation:
        presentation.properties[FAILED_TESTS_PROPERTY] = sorted(
            set(testing_metrics.failed_tests_no_tefmo)
        )
        presentation.properties[SHARDS_WITH_TEFMOCHECK_FAILURES_PROPERTY] = sorted(
            set(
                testing_metrics.shards_with_tefmocheck_failures
                + testing_metrics.shards_with_mass_failures
            )
        )
        if testing_metrics.shards_with_mass_failures:
            presentation.properties[SHARDS_WITH_MASS_FAILURES_PROPERTY] = (
                testing_metrics.shards_with_mass_failures
            )
        if testing_metrics.shard_to_failed_tests:
            presentation.properties[SHARD_TO_FAILED_TESTS_PROPERTY] = (
                testing_metrics.shard_to_failed_tests
            )
        if testing_metrics.failure_modes:
            presentation.properties[FAILURE_MODES_PROPERTY] = (
                testing_metrics.failure_modes
            )
        if previous_failed_test_shards:
            passed_shards_skipped = [
                task_request
                for task_request in orchestration_inputs.task_requests
                if (
                    api.testing.shard_name_from_task(task_request.name)
                    not in previous_failed_test_shards
                )
            ]
            presentation.properties[REUSED_SHARD_COUNT_PROPERTY] = len(
                passed_shards_skipped
            )
            if props.only_run_previously_failed_tests and previous_failed_tests:
                presentation.properties[RERAN_TEST_COUNT_PROPERTY] = len(
                    previous_failed_tests
                )
    # Consumed by the coverage recipe.
    with api.step.nest("report swarming task ids") as presentation:
        presentation.properties["test-swarming-task-ids"] = testing_metrics.task_ids

    api.testing.raise_failures(testing_metrics)

    restrict_cv_reuse_for_active_exoneration(api, testing_metrics.exonerated_tests)

    return (
        skipped_results
        + testing_metrics.successful_results
        + testing_metrics.exonerated_results
    ), testing_tasks


def restrict_cv_reuse_for_active_exoneration(
    api: DEPS, exonerated_tests: Sequence[str]
) -> None:
    """Restrict CV reuse away from submitting runs after active exoneration.

    Exonerated dry runs and manual tryjobs remain reusable for non-submitting
    modes (avoiding redundant rebuilds across dry runs), but are blocked from
    FULL_RUN/CQ_MODE_MEGA_FULL_RUN so CQ+2 still runs a fresh pass before
    landing. Submitting runs stay unrestricted because they have already run in
    submitting mode, allowing subsequent CQ+2 retries (e.g. after an unrelated
    builder or merge failure) to reuse this build rather than restarting from
    scratch.
    """
    if exonerated_tests and (
        not api.cv.active
        or api.cv.run_mode not in (api.cv.FULL_RUN, "CQ_MODE_MEGA_FULL_RUN")
    ):
        api.step.empty("restrict CV build reuse")
        api.cv.allow_reuse_for(
            api.cv.DRY_RUN,
            api.cv.QUICK_DRY_RUN,
            api.cv.NEW_PATCHSET_RUN,
            "CQ_MODE_MEGA_DRY_RUN",
        )


def get_exoneration_summary(build: build_pb2.Build) -> dict[str, Any] | None:
    """Returns the exoneration summary output property from build, if present."""
    if EXONERATION_SUMMARY_PROPERTY not in build.output.properties:
        return None
    return json_format.MessageToDict(
        cast(struct_pb2.Struct, build.output.properties[EXONERATION_SUMMARY_PROPERTY])
    )


def get_active_exonerated_tests(build: build_pb2.Build) -> list[str]:
    """Returns candidate tests actively exonerated in build."""
    summary = get_exoneration_summary(build)
    if not summary or summary.get("mode") != "active":
        return []
    return list(summary.get("candidate_tests") or ())


def get_shard_to_failed_tests_map(build: build_pb2.Build) -> dict[str, list[str]]:
    if SHARD_TO_FAILED_TESTS_PROPERTY not in build.output.properties:
        return {}
    return json_format.MessageToDict(
        cast(struct_pb2.Struct, build.output.properties[SHARD_TO_FAILED_TESTS_PROPERTY])
    )


def get_failed_tests(shard_to_failed_tests_map: dict[str, list[str]]) -> list[str]:
    failed_tests = []
    for shard in shard_to_failed_tests_map:
        failed_tests.extend(shard_to_failed_tests_map[shard])
    return failed_tests


def get_shards_to_rerun(build: build_pb2.Build) -> list[str]:
    if SHARD_TO_FAILED_TESTS_PROPERTY not in build.output.properties:
        return []
    return list(
        cast(
            struct_pb2.Struct, build.output.properties[SHARD_TO_FAILED_TESTS_PROPERTY]
        ).keys()
    )


def get_shards_with_tefmocheck_failures(build: build_pb2.Build) -> list[str]:
    if SHARDS_WITH_TEFMOCHECK_FAILURES_PROPERTY not in build.output.properties:
        return []
    return list(
        cast(
            Iterable[str],
            build.output.properties[SHARDS_WITH_TEFMOCHECK_FAILURES_PROPERTY],
        )
    )


def get_skipped_results_from_skipped_shards(
    api: DEPS,
    skipped_shards: Sequence[Shard],
) -> list[FuchsiaTestResults]:
    return api.testing.test_results_from_skipped_shards(skipped_shards)


def collect_test_orchestration_inputs(
    api: DEPS, build_proto: build_pb2.Build, without_cl: bool
) -> tuple[TestOrchestrationInputs, str]:
    """Downloads archived orchestration inputs from a build.

    Args:
        build_proto (Build): The Build proto for the build that produced the
            test orchestration inputs.
        without_cl (bool): Whether to download the "without CL" build.  If false,
            this downloads the "with CL" build.

    Returns:
        FuchsiaBuildApi.TestOrchestrationInputs, hash (str)

    Raises:
        An InfraFailure if the required property is not found.
    """
    prop_name = api.build.test_orchestration_inputs_property_name(without_cl)
    orchestration_inputs_hash = api.subbuild.get_property(build_proto, prop_name)
    return (
        api.build.download_test_orchestration_inputs(orchestration_inputs_hash),
        orchestration_inputs_hash,
    )


def compute_ctf_fidl_coverage(
    api: DEPS,
    fidl_coverage_tool_dir: config_types.Path,
    fidl_coverage_api_file: config_types.Path,
    results: Iterable[FuchsiaTestResults],
) -> None:
    json_output_key = "ctf_coverage_json"
    json_file_name = "ctf_fidl_coverage.json"
    json_condensed_output_key = "ctf_condensed_json"
    json_condensed_file_name = "ctf_fidl_coverage_condensed.json"
    json_summary_output_key = "ctf_summary_json"
    json_summary_file_name = "ctf_fidl_coverage_summary.json"
    command_list = [
        fidl_coverage_tool_dir / "fidl_coverage.py",
        "check_coverage",
        "--api_file",
        fidl_coverage_api_file,
        "--json_output",
        api.json.output(name=json_output_key),
        "--condensed_json_output",
        api.json.output(name=json_condensed_output_key),
        "--summary_json_output",
        api.json.output(name=json_summary_output_key),
        "--results_dir",
    ]
    for test_results in results:
        if not test_results.skipped:
            command_list.append(test_results.results_dir)
    step = api.python3("compute CTF FIDL coverage", command_list)
    prepared_step = api.reported_step.prepare_step("report CTF FIDL coverage", step)
    prepared_step.add_artifact(
        json_file_name, api.json.dumps(step.json.outputs[json_output_key])
    )
    prepared_step.add_artifact(
        json_condensed_file_name,
        api.json.dumps(step.json.outputs[json_condensed_output_key]),
    )
    prepared_step.add_artifact(
        json_summary_file_name,
        api.json.dumps(step.json.outputs[json_summary_output_key]),
    )
    prepared_step.upload()


_TESTING_SHARD_NAME = "QEMU"


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def download_step_data(step_name_prefix: str = "") -> recipe_test_api.TestData:
        task_request_jsonish = api.testing.task_request_jsonish(
            name=_TESTING_SHARD_NAME
        )
        return (
            api.testing.task_requests_step_data(
                [task_request_jsonish],
                step_name_prefix
                + "build.download test orchestration inputs.load task requests",
            )
            + api.step_data(
                step_name_prefix
                + "build.download test orchestration inputs.load shards",
                api.file.read_json(
                    [
                        api.testsharder.shard_to_dict(
                            api.testsharder.shard(
                                name=_TESTING_SHARD_NAME,
                                dimensions=dict(device_type="QEMU", cpu="x64"),
                                env_name="QEMU-x64",
                            )
                        )
                    ]
                ),
            )
            + api.step_data(
                step_name_prefix
                + "build.download test orchestration inputs.load triage sources",
                api.file.read_json(
                    ["triage/config.triage", "other/triage/config.triage"]
                ),
            )
        )

    def test_step_data(
        id: str = "610",
        failure: bool = False,
        skip_download_step: bool = False,
        step_name_prefix: str = "",
        shard_name: str = _TESTING_SHARD_NAME,
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        outputs = ["out/path/to/output/file"]
        step_data = api.testing.task_retry_step_data(
            [api.swarming.task_result(id=id, name=shard_name, outputs=outputs)],
            step_name_prefix=step_name_prefix,
        ) + api.testing.test_step_data(
            shard_name=shard_name,
            failure=failure,
            step_name_prefix=step_name_prefix,
            **kwargs,
        )
        if not skip_download_step:
            step_data += download_step_data(step_name_prefix=step_name_prefix)
        return step_data

    def properties(
        run_tests: bool = True,
        run_fxt_tests: bool = False,
        artifact_gcs_bucket: str | None = None,
        max_attempts: int | None = None,
        retry_task_on_test_failure: bool = False,
        tap_projects: Sequence[str] = (),
        guitar_config: struct_pb2.Struct | None = None,
        piper_presubmit: bool = False,
        do_not_rebase_patch: bool = False,
        allow_no_tests: bool = False,
        upload_to_catapult: bool = False,
        mock_generate_filtered_files: bool = False,
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        test_spec = None
        if run_tests:
            test_spec = Fuchsia.Test(
                swarming_expiration_timeout_secs=10 * 60,
                swarming_io_timeout_secs=5 * 60,
                swarming_grace_period_secs=30,
                botanist_grace_period_secs=60,
                max_attempts=max_attempts,
                retry_task_on_test_failure=retry_task_on_test_failure,
                allow_no_tests=allow_no_tests,
                catapult_dashboard_master="catapult_dashboard_master"
                if upload_to_catapult
                else "",
                catapult_dashboard_bot="catapult_dashboard_bot"
                if upload_to_catapult
                else "",
            )
        if run_fxt_tests:
            kwargs["fxt_options"] = api.fxt.Options(
                tap_projects=tap_projects,
                guitar_config=guitar_config,
                piper_presubmit=piper_presubmit,
                timeout_secs=60 * 60,
            )
            kwargs["guitar_test_filter_exprs"] = ["deps(//foo)"]

        res = api.properties(
            InputProperties(
                spec=Fuchsia(
                    checkout=Fuchsia.Checkout(
                        manifest="manifest",
                        remote="remote",
                        do_not_rebase_patch=do_not_rebase_patch,
                    ),
                    build=Fuchsia.Build(
                        run_tests=run_tests,
                    ),
                    test=test_spec,
                    artifact_gcs_bucket=artifact_gcs_bucket,
                ),
                **kwargs,
            )
        )
        if mock_generate_filtered_files:
            res += api.test_filterer.mock_generate_filtered_files(
                skipped_shards=[
                    {
                        "name": _TESTING_SHARD_NAME,
                        "skippable": True,
                        "env_name": "QEMU-x64",
                        "environment": {
                            "dimensions": {"device_type": "QEMU", "cpu": "x64"}
                        },
                        "targets_fuchsia": True,
                        "host_cpu": "QEMU",
                        "summary_if_skipped": {
                            "tests": [
                                {
                                    "name": "test1",
                                    "result": "SKIP",
                                },
                            ],
                        },
                        "tests": [
                            {
                                "name": "test1",
                            },
                            {
                                "name": "test2",
                            },
                        ],
                    }
                ],
                filtered_task_requests=[
                    {
                        "name": _TESTING_SHARD_NAME,
                        "tags": [
                            "test_environment_name:QEMU-x64",
                        ],
                        "task_slices": [
                            {
                                "properties": {
                                    "dimensions": [
                                        {"key": "pool", "value": "fuchsia.tests"},
                                    ],
                                },
                            }
                        ],
                    },
                ],
            )
        return res

    child_build = api.subbuild.ci_build_message(
        builder="builder-subbuild",
        input_props={"parent_id": "123123"},
        output_props={
            "integration-revision-count": 1,
            "test_orchestration_inputs_digest": "abc",
            "got_revision": "abcdef",
            "checkout_info": {"manifest": "foo"},
            "resultdb_sources": {
                "gitiles_commit": {
                    "host": "foo.googlesource.com",
                    "project": "bar",
                    "commit_hash": "abc123",
                    "ref": "refs/heads/main",
                    "position": 2134,
                }
            },
            "experiment_specs": ["use_ffx_strict:50"],
            "enabled_experiments": ["use_ffx_strict"],
        },
        status="SUCCESS",
    )
    child_build.steps.add().MergeFrom(
        json_format.ParseDict(
            {
                "name": "build",
                "logs": [
                    {"name": "foo.txt", "view_url": "https://logs.example.com/foo.txt"},
                    {"name": "bar.txt", "view_url": "https://logs.example.com/bar.txt"},
                ],
                "summary_markdown": "* [link1](https://example.com/link1)\n* [link2](https://example.com/link2)",
            },
            step_pb2.Step(),
        )
    )

    failed_child_build = api.subbuild.ci_build_message(
        builder="builder-subbuild",
        output_props={
            "integration-revision-count": 1,
            "test_orchestration_inputs_digest": "abc",
            "got_revision": "abcdef",
            "rpl_files": ["log.rrpl"],
            "cached_revision": "abc132",
        },
        status="FAILURE",
    )
    failed_child_build.summary_markdown = "failed to build fuchsia"

    canceled_child_build = api.subbuild.ci_build_message(
        builder="builder-subbuild",
        status="CANCELED",
    )
    canceled_child_build.summary_markdown = "build canceled"

    skipped_child_build = api.subbuild.try_build_message(
        builder="builder-subbuild",
        output_props={"skipped_because_unaffected": True, "got_revision": "abcdef"},
        status="SUCCESS",
    )

    build_only_child_build = api.subbuild.try_build_message(
        builder="builder-subbuild",
        output_props={
            # The parent build should respect the child's `build_only` output
            # property.
            "build_only": True,
            "integration-revision-count": 1,
            "test_orchestration_inputs_digest": "abc",
            "got_revision": "abcdef",
        },
        status="SUCCESS",
    )

    failed_try_child_build = api.subbuild.try_build_message(
        builder="builder-subbuild",
        output_props={
            "integration-revision-count": 1,
            "test_orchestration_inputs_digest": "abc",
            "got_revision": "abcdef",
        },
        status="FAILURE",
    )

    infra_failure_child_build = api.subbuild.ci_build_message(
        builder="builder-subbuild",
        output_props={
            "integration-revision-count": 1,
            "test_orchestration_inputs_digest": "abc",
            "got_revision": "abcdef",
        },
        status="INFRA_FAILURE",
    )
    infra_failure_child_build.summary_markdown = "checkout timed out\nafter 30m"

    subbuild_that_runs_tests_on_reused_fuchsia_build = api.subbuild.try_build_message(
        builder="builder",
        status="SUCCESS",
    )

    subbuild_that_skips_passed_test_shards = api.subbuild.try_build_message(
        builder="builder",
        status="SUCCESS",
        output_props={
            REUSED_SHARD_COUNT_PROPERTY: 3,
        },
    )

    subbuild_that_only_reruns_failed_tests = api.subbuild.try_build_message(
        builder="builder",
        status="SUCCESS",
        output_props={
            REUSED_SHARD_COUNT_PROPERTY: 3,
            RERAN_TEST_COUNT_PROPERTY: 8,
        },
    )

    subbuild_that_runs_tests_on_reused_fuchsia_build_with_failed_tests = (
        api.subbuild.try_build_message(
            builder="builder",
            status="FAILURE",
        )
    )

    previous_child_build = api.subbuild.try_build_message(
        builder="builder-subbuild",
        input_props={"parent_id": "123123"},
        output_props={
            "integration-revision-count": 1,
            "test_orchestration_inputs_digest": "abc",
            "got_revision": "abcdef",
            "checkout_info": {"manifest": "foo"},
            "run_all_tests": True,
            "resultdb_sources": {
                "gitiles_commit": {
                    "host": "foo.googlesource.com",
                    "project": "bar",
                    "commit_hash": "abc123",
                    "ref": "refs/heads/main",
                    "position": 2134,
                }
            },
            "experiment_specs": ["use_ffx_strict:50"],
            "enabled_experiments": ["use_ffx_strict"],
        },
        status="SUCCESS",
    )
    previous_child_build.steps.add().MergeFrom(
        json_format.ParseDict(
            {
                "name": "build",
                "logs": [
                    {"name": "foo.txt", "view_url": "https://logs.example.com/foo.txt"},
                    {"name": "bar.txt", "view_url": "https://logs.example.com/bar.txt"},
                ],
                "summary_markdown": "* [link1](https://example.com/link1)\n* [link2](https://example.com/link2)",
            },
            step_pb2.Step(),
        )
    )
    previous_child_build.id = 8945511751514863183

    previous_child_build_without_run_all_tests = build_pb2.Build()
    previous_child_build_without_run_all_tests.CopyFrom(previous_child_build)
    del previous_child_build_without_run_all_tests.output.properties["run_all_tests"]

    failed_previous_child_build = api.subbuild.try_build_message(
        builder="builder-subbuild",
        input_props={"parent_id": "123123"},
        output_props={
            "integration-revision-count": 1,
            "test_orchestration_inputs_digest": "abc",
            "got_revision": "abcdef",
            "checkout_info": {"manifest": "foo"},
            "resultdb_sources": {
                "gitiles_commit": {
                    "host": "foo.googlesource.com",
                    "project": "bar",
                    "commit_hash": "abc123",
                    "ref": "refs/heads/main",
                    "position": 2134,
                }
            },
            "experiment_specs": ["use_ffx_strict:50"],
            "enabled_experiments": ["use_ffx_strict"],
        },
        status="FAILURE",
    )
    failed_previous_child_build.id = 8945511751514863184

    previous_build = api.buildbucket.try_build_message(
        git_repo="https://fuchsia.googlesource.com/fuchsia",
        execution_timeout=10 * 60 * 60,
        project="fuchsia",
        on_backend=True,
        build_id=8945511751514863182,
    )
    previous_build.output.properties["child_build_id"] = str(previous_child_build.id)

    previous_build_with_failed_child_build = api.buildbucket.try_build_message(
        git_repo="https://fuchsia.googlesource.com/fuchsia",
        execution_timeout=10 * 60 * 60,
        project="fuchsia",
        on_backend=True,
        build_id=8945511751514863182,
    )
    previous_build_with_failed_child_build.output.properties["child_build_id"] = str(
        failed_previous_child_build.id
    )

    previous_build_with_extra_parameters = api.buildbucket.try_build_message(
        git_repo="https://fuchsia.googlesource.com/fuchsia",
        execution_timeout=10 * 60 * 60,
        project="fuchsia",
        on_backend=True,
        build_id=8945511751514863182,
    )
    previous_build_with_extra_parameters.output.properties["child_build_id"] = str(
        previous_child_build.id
    )
    previous_build_with_extra_parameters.infra.buildbucket.requested_properties[
        "$recipe_engine/cq"
    ] = "test_value"
    previous_build_with_extra_parameters.infra.buildbucket.requested_properties[
        "$recipe_engine/cv"
    ] = "test_value"
    previous_build_with_extra_parameters.infra.buildbucket.requested_properties[
        "extra_parameter"
    ] = "test_value"

    previous_build_with_failed_tests = api.buildbucket.try_build_message(
        git_repo="https://fuchsia.googlesource.com/fuchsia",
        execution_timeout=10 * 60 * 60,
        project="fuchsia",
        on_backend=True,
        build_id=8945511751514863182,
    )
    previous_build_with_failed_tests.output.properties["child_build_id"] = str(
        previous_child_build.id
    )
    previous_build_with_failed_tests.output.properties[
        SHARD_TO_FAILED_TESTS_PROPERTY
    ] = {"QEMU": ["fakeTest1", "fakeTest2"], "unaffected:NUC": ["test1"]}
    previous_build_with_failed_tests.output.properties[
        SHARDS_WITH_TEFMOCHECK_FAILURES_PROPERTY
    ] = ["QEMU"]
    previous_build_with_failed_tests.steps.add().MergeFrom(
        json_format.ParseDict(
            {
                "name": "failures|QEMU",
            },
            step_pb2.Step(),
        )
    )

    yield (
        api.buildbucket_util.test(
            "run_all_tests_on_presubmit_retries_if_run_all_tests_was_set", tryjob=True
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            only_run_previously_failed_tests=True,
            child_build_id=str(previous_child_build.id),
            previous_build_id=str(previous_build_with_failed_tests.id),
            mock_generate_filtered_files=True,
        )
        + api.buildbucket.simulated_get(
            previous_child_build,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_failed_tests,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data()
        + api.testing.task_requests_step_data(
            [
                api.testing.task_request_jsonish(name="QEMU"),
                api.testing.task_request_jsonish(name="AEMU"),
            ],
            "build.download test orchestration inputs.load task requests",
        )
    )

    # Simulate a parent build that triggers a subbuild where previous build artifacts
    # are reused, previously passed test shards are skipped, and only tests that failed
    # previously are rerun. Test that metrics for CQ retries are recorded correctly.
    yield (
        api.buildbucket_util.test(
            "only_rerun_failed_tests_on_cq_retry_parent_build", tryjob=True
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            only_run_previously_failed_tests=True,
        )
        + api.buildbucket.simulated_search_results(
            [previous_build_with_failed_tests],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.subbuild.child_build_steps(
            builds=[subbuild_that_only_reruns_failed_tests],
            launch_step="run tests reusing previous child build",
            collect_step="run tests reusing previous child build",
        )
    )

    # Simulate a subbuild reusing previous build artifacts, skipping previously passed test shards,
    # and only rerunning tests that failed previously. Test that only previously failed tests are
    # rerun, with boosted priority.
    yield (
        api.buildbucket_util.test(
            "only_rerun_failed_tests_on_cq_retry_on_subbuild", tryjob=True
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            only_run_previously_failed_tests=True,
            child_build_id=str(previous_child_build_without_run_all_tests.id),
            previous_build_id=str(previous_build_with_failed_tests.id),
        )
        + api.buildbucket.simulated_get(
            previous_child_build_without_run_all_tests,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_failed_tests,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data()
        + api.testing.task_requests_step_data(
            [
                api.testing.task_request_jsonish(name="QEMU"),
                api.testing.task_request_jsonish(name="AEMU"),
            ],
            "build.download test orchestration inputs.load task requests",
        )
        + api.build.load_shards(
            nesting="build",
            shards=[
                api.testsharder.shard_to_dict(
                    api.testsharder.shard(
                        name=_TESTING_SHARD_NAME,
                        dimensions=dict(device_type="QEMU", cpu="x64"),
                        env_name="QEMU-x64",
                    )
                ),
                {
                    "name": "unaffected:NUC",
                    "skippable": True,
                    "env_name": "NUC-x64",
                    "environment": {"dimensions": {"device_type": "NUC", "cpu": "x64"}},
                    "host_cpu": "x64",
                    "summary_if_skipped": {
                        "tests": [
                            {"name": "test1", "result": "SKIP"},
                            {"name": "test2", "result": "SKIP"},
                        ],
                    },
                    "tests": [
                        {"name": "test1", "result": "SKIP"},
                        {"name": "test2", "result": "SKIP"},
                    ],
                },
            ],
        )
        + api.test_filterer.mock_generate_filtered_files(
            nesting="",
            skipped_shards=[
                {
                    "name": "unaffected:NUC",
                    "skippable": True,
                    "env_name": "NUC-x64",
                    "environment": {"dimensions": {"device_type": "NUC", "cpu": "x64"}},
                    "targets_fuchsia": True,
                    "host_cpu": "NUC",
                    "summary_if_skipped": {
                        "tests": [
                            {
                                "name": "test1",
                                "result": "SKIP",
                            },
                        ],
                    },
                    "tests": [
                        {
                            "name": "test1",
                            "result": "SKIP",
                        },
                        {
                            "name": "test2",
                            "result": "SKIP",
                        },
                    ],
                }
            ],
            filtered_task_requests=[
                {
                    "name": "QEMU|builder",
                    "priority": 200,
                    "realm": "turquoise:global.try",
                    "service_account": "fake-service-account@fuchsia-infra.iam.gserviceaccount.com",
                    "tags": [
                        "board:boards/nuc.gni",
                        "build_type:debug",
                        "buildbucket_bucket:global.try",
                        "buildbucket_builder:bringup.nuc-asan",
                        "is_boot_test:false",
                        "test_environment_name:QEMU-x64",
                    ],
                    "task_slices": [
                        {
                            "expiration_secs": 3600,
                            "properties": {
                                "cas_input_root": {
                                    "cas_instance": "projects/chrome-swarming/instances/default_instance",
                                    "digest": {
                                        "hash": "ffdc976cc20f2c9bdf4a7dfc4a64fdf1baf01f3b646469d78d42389b3a461751",
                                        "size_bytes": 159,
                                    },
                                },
                                "execution_timeout_secs": 1796,
                                "grace_period_secs": 30,
                                "idempotent": False,
                                "io_timeout_secs": 420,
                                "containment": {"containment_type": "NONE"},
                                "dimensions": [
                                    {"key": "cpu", "value": "arm64"},
                                    {"key": "kvm", "value": "1"},
                                    {"key": "os", "value": "Debian"},
                                    {"key": "pool", "value": "fuchsia.tests"},
                                ],
                            },
                            "wait_for_capacity": True,
                        }
                    ],
                }
            ],
        )
    )

    # Simulate a parent build that triggers a subbuild where previous build artifacts
    # are reused and previously passed test shards are skipped. Test that metrics for
    # CQ retries are recorded correctly.
    yield (
        api.buildbucket_util.test(
            "skip_previously_passed_test_shards_on_cq_retry_parent_build", tryjob=True
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
        )
        + api.buildbucket.simulated_search_results(
            [previous_build_with_failed_tests],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.subbuild.child_build_steps(
            builds=[subbuild_that_skips_passed_test_shards],
            launch_step="run tests reusing previous child build",
            collect_step="run tests reusing previous child build",
        )
    )

    # Simulate a subbuild reusing previous build artifacts and skipping previously passed test shards.
    # Test that previously passed test shards are skipped correctly.
    yield (
        api.buildbucket_util.test(
            "skip_previously_passed_test_shards_on_cq_retry_on_subbuild", tryjob=True
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            child_build_id=str(previous_child_build.id),
            previous_build_id=str(previous_build_with_failed_tests.id),
            mock_generate_filtered_files=True,
        )
        + api.buildbucket.simulated_get(
            previous_child_build,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_failed_tests,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data()
    )

    # Simulate a subbuild reusing previous build artifacts where the previous
    # build didn't record any failed tests, so all shards are rerun. Test that
    # task priorities are not boosted.
    yield (
        api.buildbucket_util.test(
            "no_priority_boost_on_cq_retry_without_failed_tests", tryjob=True
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            child_build_id=str(previous_child_build_without_run_all_tests.id),
            previous_build_id=str(previous_build.id),
            mock_generate_filtered_files=True,
        )
        + api.buildbucket.simulated_get(
            previous_child_build_without_run_all_tests,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data()
    )

    yield (
        api.buildbucket_util.test("skip_building_fuchsia_on_cq_retry", tryjob=True)
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
        )
        + api.buildbucket.simulated_search_results(
            [previous_build],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.subbuild.child_build_steps(
            builds=[subbuild_that_runs_tests_on_reused_fuchsia_build],
            launch_step="run tests reusing previous child build",
            collect_step="run tests reusing previous child build",
        )
    )

    yield (
        api.buildbucket_util.test(
            "skip_building_fuchsia_on_cq_retry_previous_child_build_failed", tryjob=True
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            mock_generate_filtered_files=True,
        )
        + api.buildbucket.simulated_search_results(
            [previous_build_with_failed_child_build],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.buildbucket.simulated_get(
            failed_previous_child_build,
            step_name="check if building fuchsia can be skipped.buildbucket.get",
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + test_step_data()
    )

    yield (
        api.buildbucket_util.test(
            "skip_building_fuchsia_on_cq_retry_tests_failed_when_reusing_fuchsia_build",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
        )
        + api.test_filterer.mock_generate_filtered_files(
            nesting="build and run tests with latest source code",
            skipped_shards=[],
            filtered_task_requests=[],
        )
        + api.buildbucket.simulated_search_results(
            [previous_build],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.subbuild.child_build_steps(
            builds=[child_build],
            step_name_prefix="build and run tests with latest source code.",
        )
        + api.subbuild.child_build_steps(
            builds=[subbuild_that_runs_tests_on_reused_fuchsia_build_with_failed_tests],
            launch_step="run tests reusing previous child build",
            collect_step="run tests reusing previous child build",
        )
    )

    yield (
        api.buildbucket_util.test(
            "skip_building_fuchsia_on_cq_retry_tests_extra_parameters",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            max_attempts=1,
            do_not_rebase_patch=True,
            skip_building_fuchsia_on_cq_retry=True,
            mock_generate_filtered_files=True,
        )
        + api.buildbucket.simulated_search_results(
            [previous_build_with_extra_parameters],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + test_step_data()
    )

    yield (
        api.buildbucket_util.test("skip_building_fuchsia_on_cq_retry_no_cl")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            mock_generate_filtered_files=True,
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + test_step_data()
    )

    yield (
        api.buildbucket_util.test("there_are_no_shards_to_skip", tryjob=True)
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            child_build_id=str(previous_child_build.id),
            previous_build_id=str(previous_build.id),
            mock_generate_filtered_files=True,
        )
        + api.buildbucket.simulated_get(
            previous_child_build,
            step_name="build.buildbucket.get",
        )
        + test_step_data()
    )

    yield (
        api.buildbucket_util.test("successful_build_and_test")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            upload_to_catapult=True,
            mock_generate_filtered_files=True,
        )
        + api.properties(**{"$fuchsia/bisector": {"enabled": True}})
        + api.subbuild.child_build_steps(builds=[child_build])
        + test_step_data()
    )

    yield (
        api.buildbucket_util.test("successful_local_build_and_test")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            local_build_artifacts_cas_digest="12345/123",
            local_build_dir="out/not-default",
            upload_to_catapult=True,
            mock_generate_filtered_files=True,
        )
        + api.step_data(
            "build.read shards",
            api.file.read_json(
                [
                    api.testsharder.shard_to_dict(
                        api.testsharder.shard(
                            name="QEMU",
                            dimensions=dict(device_type="QEMU"),
                            build_metadata=dict(target_arch="x64"),
                        )
                    ),
                ]
            ),
        )
        + test_step_data(skip_download_step=True)
    )

    yield (
        api.buildbucket_util.test("successful_local_build_and_test_contents_only")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            build_dir_contents_cas_digest="12345/123",
            upload_to_catapult=True,
            mock_generate_filtered_files=True,
        )
        + api.step_data(
            "build.read shards",
            api.file.read_json(
                [
                    api.testsharder.shard_to_dict(
                        api.testsharder.shard(
                            name="QEMU",
                            dimensions=dict(device_type="QEMU"),
                            build_metadata=dict(target_arch="x64"),
                        )
                    ),
                ]
            ),
        )
        + test_step_data(skip_download_step=True)
    )

    yield (
        api.buildbucket_util.test("local_build_with_both_digests_fails")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            local_build_artifacts_cas_digest="12345/123",
            build_dir_contents_cas_digest="12345/123",
            local_build_dir="out/not-default",
        )
        + api.expect_status("FAILURE")
    )

    yield (
        api.buildbucket_util.test("skipped_because_unaffected")
        + properties()
        + api.subbuild.child_build_steps(builds=[skipped_child_build])
    )

    # Cover the case where the build succeeds but one or more tests fail.
    yield (
        api.buildbucket_util.test("failed_tests_cq", tryjob=True, status="FAILURE")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            max_attempts=1,
            do_not_rebase_patch=True,
            upload_to_catapult=True,
            mock_generate_filtered_files=True,
        )
        + api.properties(
            **{"$fuchsia/autocorrelator": {"ci_bucket": "ci", "ci_builder": "builder"}}
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        # Pass max_attempts=1 because it keeps the test expectations
        # simpler. Otherwise we would have to generate test expectations
        # for a retry of the failed task.
        + test_step_data(failure=True)
        + api.autocorrelator.check_try(
            [{"build_id": "456", "score": 0.98, "is_green": False}]
        )
        + api.autocorrelator.check_ci(
            {
                "build_id": "789",
                "score": 0.96,
                "is_green": False,
                "commit_dist": 0,
            }
        )
    )

    yield (
        api.buildbucket_util.test(
            "failed_tests_cq_no_rebase", tryjob=True, status="FAILURE"
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            max_attempts=1,
            do_not_rebase_patch=True,
            mock_generate_filtered_files=True,
        )
        + api.properties(
            **{"$fuchsia/autocorrelator": {"ci_bucket": "ci", "ci_builder": "builder"}}
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        # Pass max_attempts=1 because it keeps the test expectations
        # simpler. Otherwise we would have to generate test expectations
        # for a retry of the failed task.
        + test_step_data(failure=True)
    )

    # Test that if one shard fails after max_attempts, there are no further
    # retries of another shard that fails.
    def test_stopping_after_max_attempts() -> recipe_test_api.TestData:
        outputs = ["out/path/to/output/file"]
        shards = [
            {
                "name": "Shard1",
                "env_name": "QEMU-x64",
                "environment": {
                    "dimensions": {
                        "os": "Debian",
                    }
                },
                "host_cpu": "x64",
                "skippable": False,
                "tests": [
                    {
                        "name": "test1",
                    },
                ],
            },
            {
                "name": "Shard2",
                "env_name": "QEMU-x64",
                "environment": {
                    "dimensions": {
                        "os": "Debian",
                    }
                },
                "host_cpu": "x64",
                "skippable": False,
                "tests": [
                    {
                        "name": "test2",
                    },
                ],
            },
        ]
        return (
            api.buildbucket_util.test("stop_after_max_attempts", status="FAILURE")
            + properties(
                artifact_gcs_bucket="gcs-bucket",
                # This will cause Shard2 to want to retry after it fails, but it
                # won't get to because Shard1 will have already failed the max
                # attempts.
                retry_task_on_test_failure=True,
            )
            + api.test_filterer.mock_generate_filtered_files(
                skipped_shards=shards,
                filtered_task_requests=[
                    {
                        "name": "Shard1",
                        "tags": [
                            "test_environment_name:QEMU-x64",
                        ],
                        "task_slices": [
                            {
                                "properties": {
                                    "dimensions": [
                                        {"key": "pool", "value": "fuchsia.tests"},
                                    ],
                                },
                            }
                        ],
                    },
                    {
                        "name": "Shard2",
                        "tags": [
                            "test_environment_name:QEMU-x64",
                        ],
                        "task_slices": [
                            {
                                "properties": {
                                    "dimensions": [
                                        {"key": "pool", "value": "fuchsia.tests"},
                                    ],
                                },
                            }
                        ],
                    },
                ],
            )
            + api.subbuild.child_build_steps(builds=[child_build])
            # Expectations for shard task descriptions.
            + api.testing.task_requests_step_data(
                [
                    api.testing.task_request_jsonish(name="Shard1"),
                    api.testing.task_request_jsonish(name="Shard2"),
                ],
                "build.download test orchestration inputs.load task requests",
            )
            + api.step_data(
                "build.download test orchestration inputs.load shards",
                api.file.read_json(shards),
            )
            + api.step_data(
                "build.download test orchestration inputs.load triage sources",
                api.file.read_json(
                    ["triage/config.triage", "other/triage/config.triage"]
                ),
            )
            # Expectations for the task launch steps.
            + api.swarming_retry.trigger_data("Shard1", "500", attempt=0)
            + api.swarming_retry.trigger_data("Shard2", "600", attempt=0)
            # Shard1 fails.  (Here the Swarming task returns a failure
            # status.)
            + api.swarming_retry.collect_data(
                [
                    api.swarming.task_result(
                        id="500", name="Shard1", outputs=outputs, failure=True
                    )
                ],
                iteration=0,
            )
            # Shard1 is retried and it fails a second time.  It is not
            # retried again because it has reached its limit of
            # max_attempts=2.
            + api.swarming_retry.trigger_data("Shard1", "501", attempt=1, iteration=1)
            + api.swarming_retry.collect_data(
                [
                    api.swarming.task_result(
                        id="501", name="Shard1", outputs=outputs, failure=True
                    )
                ],
                iteration=1,
            )
            # Shard2 fails.  It is not retried because the other shard
            # reached its max_attempts limit.  (The Swarming task returns a
            # success status but there are Fuchsia test failures.)
            + api.swarming_retry.collect_data(
                [api.swarming.task_result(id="600", name="Shard2", outputs=outputs)],
                iteration=2,
            )
            + api.testing.test_step_data(shard_name="Shard2", failure=True, iteration=2)
        )

    yield test_stopping_after_max_attempts()

    def test_stopping_after_failed_affected() -> recipe_test_api.TestData:
        outputs = ["out/path/to/output/file"]
        shards = [
            {
                "name": "affected:Shard1",
                "env_name": "QEMU-x64",
                "environment": {
                    "dimensions": {
                        "os": "Debian",
                    }
                },
                "host_cpu": "x64",
                "skippable": False,
                "tests": [
                    {
                        "name": "test1",
                    },
                ],
            },
            {
                "name": "Shard2",
                "env_name": "QEMU-x64",
                "environment": {
                    "dimensions": {
                        "os": "Debian",
                    }
                },
                "host_cpu": "x64",
                "skippable": False,
                "tests": [
                    {
                        "name": "test2",
                    },
                ],
            },
        ]
        return (
            api.buildbucket_util.test("stop_after_failed_affected", status="FAILURE")
            + properties(
                artifact_gcs_bucket="gcs-bucket",
                upload_to_catapult=True,
                mock_generate_filtered_files=True,
            )
            + api.subbuild.child_build_steps(builds=[child_build])
            # Expectations for shard task descriptions.
            + api.testing.task_requests_step_data(
                [
                    api.testing.task_request_jsonish(name="affected:Shard1"),
                    api.testing.task_request_jsonish(name="Shard2"),
                ],
                "build.download test orchestration inputs.load task requests",
            )
            + api.step_data(
                "build.download test orchestration inputs.load shards",
                api.file.read_json(shards),
            )
            + api.step_data(
                "build.download test orchestration inputs.load triage sources",
                api.file.read_json(
                    ["triage/config.triage", "other/triage/config.triage"]
                ),
            )
            + api.test_filterer.mock_generate_filtered_files(
                skipped_shards=shards,
                filtered_task_requests=[
                    {
                        "name": "affected:Shard1",
                        "tags": [
                            "test_environment_name:QEMU-x64",
                        ],
                        "task_slices": [
                            {
                                "properties": {
                                    "dimensions": [
                                        {"key": "pool", "value": "fuchsia.tests"},
                                    ],
                                },
                            }
                        ],
                    },
                    {
                        "name": "Shard2",
                        "tags": [
                            "test_environment_name:QEMU-x64",
                        ],
                        "task_slices": [
                            {
                                "properties": {
                                    "dimensions": [
                                        {"key": "pool", "value": "fuchsia.tests"},
                                    ],
                                },
                            }
                        ],
                    },
                ],
            )
            # Expectations for the task launch steps.
            + api.swarming_retry.trigger_data("affected:Shard1", "500", attempt=0)
            + api.swarming_retry.trigger_data("Shard2", "600", attempt=0)
            # affected:Shard1 fails.  (Here the Swarming task returns a failure
            # status.)
            + api.swarming_retry.collect_data(
                [
                    api.swarming.task_result(
                        id="500", name="affected:Shard1", outputs=outputs, failure=True
                    )
                ],
                iteration=0,
            )
            # affected:Shard1 is retried and it fails a second time.
            + api.swarming_retry.trigger_data(
                "affected:Shard1", "501", attempt=1, iteration=1
            )
            + api.swarming_retry.collect_data(
                [
                    api.swarming.task_result(
                        id="501", name="affected:Shard1", outputs=outputs
                    )
                ],
                iteration=1,
            )
            + api.testing.test_step_data(
                shard_name="affected:Shard1",
                failure=True,
                iteration=1,
            )
            # Shard2 is not collected because the affected shards completed and
            # failed.
        )

    yield test_stopping_after_failed_affected()

    # This is similar to test_step_data(), except it generates expectations
    # for multiple runs of the same shard.
    def test_step_data_perfcompare(task_id_base: int) -> recipe_test_api.TestData:
        shard_name = "QEMU"
        outputs = ["out/path/to/output/file"]
        task_id1 = str(task_id_base)
        task_id2 = str(task_id_base + 1)
        test = (
            download_step_data()
            # Expectations for the task launch steps.
            + api.swarming_retry.trigger_data("QEMU", task_id1, attempt=0)
            + api.swarming_retry.trigger_data("QEMU", task_id2, attempt=1)
            # Expectations for the Swarming "collect" steps.  The two tasks
            # complete in different invocations of "collect".
            + api.swarming_retry.collect_data(
                [
                    api.swarming.task_result(
                        id=task_id1, name=shard_name, outputs=outputs
                    )
                ],
                iteration=0,
            )
            + api.swarming_retry.collect_data(
                [
                    api.swarming.task_result(
                        id=task_id2, name=shard_name, outputs=outputs
                    )
                ],
                iteration=1,
            )
            # Expectations for the "process results" steps.
            + api.testing.test_step_data(
                shard_name=shard_name,
                iteration=0,
                extra_output_files=["results.fuchsiaperf.json"],
            )
            + api.testing.test_step_data(
                shard_name=shard_name,
                iteration=1,
                extra_output_files=["results.fuchsiaperf.json"],
            )
        )
        return test

    # Test expectations for the "without CL" recipe steps of perfcompare mode.
    def test_step_data_perfcompare_without_cl(
        task_id_base: int,
    ) -> recipe_test_api.TestData:
        test = test_step_data_perfcompare(task_id_base)

        def rename_step(old_name: str, new_name: str) -> None:
            test.step_data[new_name] = test.step_data.pop(old_name)

        rename_step(
            "build.download test orchestration inputs.load task requests",
            "build.download test orchestration inputs (2).load task requests",
        )
        rename_step(
            "build.download test orchestration inputs.load shards",
            "build.download test orchestration inputs (2).load shards",
        )
        rename_step(
            "build.download test orchestration inputs.load triage sources",
            "build.download test orchestration inputs (2).load triage sources",
        )
        launch_names = [
            "launch/collect.0.launch.QEMU (attempt 0).trigger",
            "launch/collect.0.launch.QEMU (attempt 1).trigger",
            "launch/collect.0.collect",
            "launch/collect.0.process results.QEMU.tefmocheck",
            "launch/collect.0.process results.QEMU.get extracted files",
            "launch/collect.1.collect",
            "launch/collect.1.process results.QEMU.tefmocheck",
            "launch/collect.1.process results.QEMU.get extracted files",
        ]
        for name in launch_names:
            rename_step(name, f"test without CL.{name}")
        return test

    def perf_shards_step_data(step_suffix: str = "") -> recipe_test_api.TestData:
        """Returns step data for loading shards that include a perf shard."""
        return api.step_data(
            f"build.download test orchestration inputs{step_suffix}.load shards",
            api.file.read_json(
                [
                    {
                        "name": "QEMU",
                        "skippable": False,
                        "env_name": "QEMU-x64",
                        "environment": {
                            "dimensions": {"device_type": "QEMU", "cpu": "x64"}
                        },
                        "host_cpu": "x64",
                        "is_perf": True,
                        "tests": [{"name": "test1"}],
                    }
                ]
            ),
        )

    def task_request(name: str, tags: list[str]) -> dict[str, Any]:
        return {
            "name": name,
            "tags": tags,
            "task_slices": [
                {
                    "properties": {
                        "dimensions": [
                            {"key": "pool", "value": "fuchsia.tests"},
                        ],
                    },
                }
            ],
        }

    # The QEMU shard contains perf tests. The Linux shard doesn't, so it isn't
    # run in perfcompare mode.
    perfcompare_filtered_task_requests = [
        task_request("QEMU", ["test_environment_name:QEMU-x64"]),
        task_request("Linux", ["test_environment_name:Linux-x64"]),
    ]

    yield (
        api.buildbucket_util.test("successful_build_and_test_perfcompare")
        # Pass a smaller value for runs_per_shard than the default for
        # perfcompare mode in order to reduce the size of the test
        # expectations output, but use a number >1 in order to test
        # multiple boots.
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            perfcompare=True,
            runs_per_shard=2,
        )
        + api.subbuild.child_build_steps(
            builds=[
                api.subbuild.ci_build_message(
                    builder="builder-subbuild",
                    output_props={
                        "integration-revision-count": 1,
                        "test_orchestration_inputs_digest": "abc",
                        "test_orchestration_inputs_digest_without_cl": "efg",
                        "got_revision": "abcdef",
                    },
                    status="SUCCESS",
                )
            ]
        )
        + api.test_filterer.mock_generate_filtered_files(
            skipped_shards=[
                {
                    "name": "QEMU",
                    "skippable": True,
                    "env_name": "QEMU-x64",
                    "environment": {
                        "dimensions": {"device_type": "QEMU", "cpu": "x64"}
                    },
                    "targets_fuchsia": True,
                    "host_cpu": "QEMU",
                    "summary_if_skipped": {
                        "tests": [
                            {
                                "name": "test1",
                                "result": "SKIP",
                            },
                        ],
                    },
                    "tests": [
                        {
                            "name": "test1",
                        },
                        {
                            "name": "test2",
                        },
                    ],
                }
            ],
            filtered_task_requests=perfcompare_filtered_task_requests,
        )
        + api.test_filterer.mock_generate_filtered_files(
            nesting="test without CL",
            skipped_shards=[
                {
                    "name": "QEMU",
                    "skippable": True,
                    "env_name": "QEMU-x64",
                    "environment": {
                        "dimensions": {"device_type": "QEMU", "cpu": "x64"}
                    },
                    "targets_fuchsia": True,
                    "host_cpu": "QEMU",
                    "summary_if_skipped": {
                        "tests": [
                            {
                                "name": "test1",
                                "result": "SKIP",
                            },
                        ],
                    },
                    "tests": [
                        {
                            "name": "test1",
                        },
                        {
                            "name": "test2",
                        },
                    ],
                }
            ],
            filtered_task_requests=perfcompare_filtered_task_requests,
        )
        + test_step_data_perfcompare(task_id_base=9900100)
        + test_step_data_perfcompare_without_cl(task_id_base=9900200)
        + perf_shards_step_data()
        + perf_shards_step_data(" (2)")
        + api.post_process(
            post_process.StepTextEquals, "filter perf tests", "running 1 of 2 tasks"
        )
        + api.post_process(
            post_process.StepTextEquals,
            "test without CL.filter perf tests",
            "running 1 of 2 tasks",
        )
    )

    yield (
        api.buildbucket_util.test("ctf_fidl_method_snooping")
        + properties(
            run_ctf_fidl_coverage=True,
            artifact_gcs_bucket="gcs-bucket",
            child_build_id=str(child_build.id),
            mock_generate_filtered_files=True,
        )
        + api.step_data(
            "build.download test orchestration inputs.load ctf fidl method summary",
            api.file.read_json(["ctf_fidl_method_summary.json"]),
        )
        + api.buildbucket.simulated_get(child_build, step_name="build.buildbucket.get")
        + test_step_data()
    )

    yield (
        api.buildbucket_util.test("child_build_provided")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            child_build_id=str(child_build.id),
            mock_generate_filtered_files=True,
        )
        + api.buildbucket.simulated_get(child_build, step_name="build.buildbucket.get")
        + test_step_data()
    )

    yield (
        api.buildbucket_util.test("build_only_failed", status="INFRA_FAILURE")
        + properties(run_tests=False)
    )

    yield (
        api.buildbucket_util.test("build_failed", status="FAILURE")
        + properties(artifact_gcs_bucket="gcs-bucket")
        + api.subbuild.child_build_steps(builds=[failed_child_build])
    )

    yield (
        api.buildbucket_util.test("build_canceled", status="CANCELED")
        + properties(artifact_gcs_bucket="gcs-bucket")
        + api.subbuild.child_build_steps(builds=[canceled_child_build])
        # We must mock global shutdown in the simulation test, otherwise the
        # engine will treat the CancelledBuild exception as a regular build
        # FAILURE rather than CANCELED. Most of the time when the child build
        # gets canceled it's because the parent is in global shutdown anyway.
        + api.runtime.global_shutdown_on_step(
            "build.wait for 1 task to complete", "after"
        )
    )

    yield (
        api.buildbucket_util.test("build_infra_failure", status="INFRA_FAILURE")
        + properties(artifact_gcs_bucket="gcs-bucket")
        + api.subbuild.child_build_steps(builds=[infra_failure_child_build])
        + api.subbuild.child_build_steps(
            builds=[infra_failure_child_build],
            launch_step="build.retry subbuild on infra failure",
            collect_step="build.retry subbuild on infra failure",
        )
    )

    yield (
        api.buildbucket_util.test(
            "build_infra_failure_recovered_on_retry", status="SUCCESS"
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            run_tests=False,
            run_fxt_tests=True,
            tap_projects=["fuchsia.tap"],
        )
        + api.subbuild.child_build_steps(builds=[infra_failure_child_build])
        + api.subbuild.child_build_steps(
            builds=[child_build],
            launch_step="build.retry subbuild on infra failure",
            collect_step="build.retry subbuild on infra failure",
        )
        + api.fxt.orchestrate_fxt_tests(guitar_project_request_ids=[])
        + api.post_process(
            post_process.MustRun,
            "build.retry subbuild on infra failure.schedule",
        )
        + api.post_process(post_process.DropExpectation)
    )

    bot_died_pre_bbagent_child_build = api.subbuild.ci_build_message(
        builder="builder-subbuild",
        status="INFRA_FAILURE",
    )
    bot_died_pre_bbagent_child_build.summary_markdown = "Task bot died."

    yield (
        api.buildbucket_util.test(
            "build_infra_failure_bot_died_pre_bbagent", status="INFRA_FAILURE"
        )
        + properties(artifact_gcs_bucket="gcs-bucket")
        + api.subbuild.child_build_steps(builds=[bot_died_pre_bbagent_child_build])
        + api.subbuild.child_build_steps(
            builds=[bot_died_pre_bbagent_child_build],
            launch_step="build.retry subbuild on infra failure",
            collect_step="build.retry subbuild on infra failure",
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

    bot_died_post_bbagent_child_build = api.subbuild.ci_build_message(
        builder="builder-subbuild",
        status="INFRA_FAILURE",
        start_time=1527292218,
        summary_markdown="Task bot died.",
    )

    yield (
        api.buildbucket_util.test(
            "build_infra_failure_bot_died_post_bbagent", status="INFRA_FAILURE"
        )
        + properties(artifact_gcs_bucket="gcs-bucket")
        + api.subbuild.child_build_steps(builds=[bot_died_post_bbagent_child_build])
        + api.subbuild.child_build_steps(
            builds=[bot_died_post_bbagent_child_build],
            launch_step="build.retry subbuild on infra failure",
            collect_step="build.retry subbuild on infra failure",
        )
        + api.post_process(
            post_process.PropertiesDoNotContain,
            "subbuild_bot_died_pre_bbagent",
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"raised infra failure: Task bot died\.$",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("build_with_led", status="FAILURE")
        + properties()
        + api.properties(
            **{
                "$recipe_engine/led": LedInputProperties(
                    led_run_id="led/user_example.com/abc123",
                ),
            }
        )
        + api.subbuild.child_build_steps(builds=[failed_child_build])
    )

    yield (
        api.buildbucket_util.test(
            "build_with_led_tryjob", tryjob=True, status="FAILURE"
        )
        + properties()
        + api.properties(
            **{
                "$recipe_engine/led": LedInputProperties(
                    led_run_id="led/user_example.com/abc123",
                ),
            }
        )
        + api.subbuild.child_build_steps(builds=[failed_try_child_build])
    )

    yield (
        api.buildbucket_util.test("successful_external_tests")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            run_tests=False,
            run_fxt_tests=True,
            tap_projects=["fuchsia.tap"],
            guitar_config=json_format.ParseDict(
                {"projectfoo": "bar"}, struct_pb2.Struct()
            ),
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.fxt.orchestrate_fxt_tests()
    )

    yield (
        api.buildbucket_util.test("successful_external_tests_tap_only")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            run_tests=False,
            run_fxt_tests=True,
            tap_projects=["fuchsia.tap"],
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.fxt.orchestrate_fxt_tests(guitar_project_request_ids=[])
    )

    yield (
        api.buildbucket_util.test("successful_external_tests_guitar_only")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            run_tests=False,
            run_fxt_tests=True,
            guitar_config=json_format.ParseDict(
                {"projectfoo": "bar"}, struct_pb2.Struct()
            ),
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.fxt.orchestrate_fxt_tests(tap_request_id="")
    )

    yield (
        api.buildbucket_util.test("successful_external_tests_presubmit_only")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            run_tests=False,
            run_fxt_tests=True,
            piper_presubmit=True,
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.fxt.orchestrate_fxt_tests(piper_presubmit=True)
    )

    yield (
        api.buildbucket_util.test("failed_external_tests", status="FAILURE")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            run_tests=False,
            run_fxt_tests=True,
            tap_projects=["fuchsia.tap"],
            guitar_config=json_format.ParseDict(
                {"projectfoo": "bar"}, struct_pb2.Struct()
            ),
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.fxt.orchestrate_fxt_tests(success=False)
    )

    no_tests_child_build = api.subbuild.try_build_message(
        builder="builder-subbuild",
        output_props={"got_revision": "abcdef"},
        status="FAILURE",
        summary_markdown="No tests to run. Did the build produce any tests?",
    )

    yield (
        api.buildbucket_util.test("no_tests_run", status="FAILURE")
        + properties(artifact_gcs_bucket="gcs-bucket")
        + api.subbuild.child_build_steps(builds=[no_tests_child_build])
    )

    no_tests_allowed_child_build = api.subbuild.try_build_message(
        builder="builder-subbuild",
        output_props={"got_revision": "abcdef", "no_tests_to_run": True},
        status="SUCCESS",
        summary_markdown=(
            "Build succeeded but there are no tests to run. This is allowed "
            "because the builder sets `allow_no_tests`."
        ),
    )

    yield (
        api.buildbucket_util.test("allow_no_tests_run")
        + properties(artifact_gcs_bucket="gcs-bucket", allow_no_tests=True)
        + api.subbuild.child_build_steps(builds=[no_tests_allowed_child_build])
    )

    yield (
        api.buildbucket_util.test("build_only_tryjob", tryjob=True)
        + properties(
            artifact_gcs_bucket="gcs-bucket",
        )
        + api.subbuild.child_build_steps(builds=[build_only_child_build])
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DoesNotRun, "construct task requests")
    )

    yield (
        api.buildbucket_util.test("target_tests")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            target_tests=["test1"],
            mock_generate_filtered_files=True,
        )
        + test_step_data(id="610", shard_name="QEMU")
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.step_data(
            "build.download test orchestration inputs.load shards",
            api.file.read_json(
                [
                    {
                        "name": "QEMU",
                        "skippable": False,
                        "env_name": "QEMU-x64",
                        "environment": {
                            "dimensions": {"device_type": "QEMU", "cpu": "x64"}
                        },
                        "host_cpu": "x64",
                        "tests": [{"name": "test1"}],
                    }
                ]
            ),
        )
    )

    # With perf_tests_only, no shards are run if none of them contain perf
    # tests.
    yield (
        api.buildbucket_util.test("perf_tests_only_without_perf_shards")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            perf_tests_only=True,
            mock_generate_filtered_files=True,
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.step_data(
            "build.download test orchestration inputs.load shards",
            api.file.read_json(
                [
                    {
                        "name": "QEMU",
                        "skippable": False,
                        "env_name": "QEMU-x64",
                        "environment": {
                            "dimensions": {"device_type": "QEMU", "cpu": "x64"}
                        },
                        "host_cpu": "x64",
                        "tests": [{"name": "test1"}],
                    }
                ]
            ),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "filter perf tests",
            "running 0 of 1 tasks",
        )
        + api.post_process(post_process.DoesNotRun, "launch/collect.0.collect")
        + api.post_process(post_process.DropExpectation)
    )

    # If the build has perf shards but they were all filtered out (e.g. by
    # target_tests), the other shards are not run.
    yield (
        api.buildbucket_util.test("perf_tests_only_no_perf_tasks_left")
        + properties(artifact_gcs_bucket="gcs-bucket", perf_tests_only=True)
        + api.subbuild.child_build_steps(builds=[child_build])
        + perf_shards_step_data()
        + api.test_filterer.mock_generate_filtered_files(
            skipped_shards=[],
            filtered_task_requests=[
                task_request("Linux", ["test_environment_name:Linux-x64"]),
            ],
        )
        + api.post_process(
            post_process.StepTextEquals, "filter perf tests", "running 0 of 1 tasks"
        )
        + api.post_process(post_process.DoesNotRun, "launch/collect.0.collect")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("target_tests_regex")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            target_tests=[".*est1"],
            mock_generate_filtered_files=True,
        )
        + test_step_data(id="610", shard_name="QEMU")
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.step_data(
            "build.download test orchestration inputs.load shards",
            api.file.read_json(
                [
                    {
                        "name": "QEMU",
                        "skippable": False,
                        "env_name": "QEMU-x64",
                        "environment": {
                            "dimensions": {"device_type": "QEMU", "cpu": "x64"}
                        },
                        "host_cpu": "x64",
                        "tests": [{"name": "test1"}],
                    }
                ]
            ),
        )
    )

    yield (
        api.buildbucket_util.test("tefmocheck_flake_on_passing_shard")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            mock_generate_filtered_files=True,
        )
        # run_count_per_test=2 sets the first run of every test to "FAIL" and
        # the final run to TestSpec.status:
        # - "hello" (status="PASS") -> ["FAIL", "PASS"] (an in-task test flake)
        # - "testing_failure_mode/..." (status="PASS") -> ["FAIL", "PASS"]
        #   (an in-task tefmocheck flake on an otherwise passing shard)
        + test_step_data(
            id="610",
            run_count_per_test=2,
            tests={
                "hello": api.testing.TestSpec(status="PASS"),
                "testing_failure_mode/string_in_log": api.testing.TestSpec(
                    status="PASS",
                    is_testing_failure_mode=True,
                ),
            },
            failure_mode={
                "result": "FLAKY",
                "failures": [
                    {
                        "name": "string_in_log",
                        "result": "FLAKY",
                    }
                ],
            },
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        # A flaked tefmocheck check on a passing shard is not recorded in
        # shards_with_tefmocheck_failures.
        + api.post_process(
            post_process.PropertyEquals,
            SHARDS_WITH_TEFMOCHECK_FAILURES_PROPERTY,
            [],
        )
        + api.post_process(
            post_process.PropertyEquals,
            FAILURE_MODES_PROPERTY,
            {
                "flakes": {
                    "string_in_log": {
                        "occurrences": [
                            {
                                "attempt": 0,
                                "shard": _TESTING_SHARD_NAME,
                                "shard_failed": False,
                            }
                        ]
                    }
                }
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "tefmocheck_flake_with_normal_test_failure",
            status="FAILURE",
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            max_attempts=1,
            mock_generate_filtered_files=True,
        )
        # run_count_per_test=2 sets the first run of every test to "FAIL" and
        # the final run to TestSpec.status:
        # - "hello" (status="FAIL") -> ["FAIL", "FAIL"] (a hard test failure)
        # - "testing_failure_mode/..." (status="PASS") -> ["FAIL", "PASS"]
        #   (an in-task tefmocheck flake)
        + test_step_data(
            id="610",
            run_count_per_test=2,
            tests={
                "hello": api.testing.TestSpec(status="FAIL"),
                "testing_failure_mode/string_in_log": api.testing.TestSpec(
                    status="PASS",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.post_process(
            post_process.PropertyEquals,
            SHARD_TO_FAILED_TESTS_PROPERTY,
            {_TESTING_SHARD_NAME: ["hello"]},
        )
        # A flaked tefmocheck check alongside a normal test failure does not
        # mark the shard as having tefmocheck failures.
        + api.post_process(
            post_process.PropertyEquals,
            SHARDS_WITH_TEFMOCHECK_FAILURES_PROPERTY,
            [],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("tefmocheck_failure_recovered_on_retry")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            max_attempts=2,
            mock_generate_filtered_files=True,
        )
        + download_step_data()
        # Swarming attempt 0 fails with a hard tefmocheck failure (["FAIL"]),
        # triggering an in-build Swarming retry.
        + api.swarming_retry.trigger_data(_TESTING_SHARD_NAME, "610", attempt=0)
        + api.swarming_retry.collect_data(
            [
                api.swarming.task_result(
                    id="610",
                    name=_TESTING_SHARD_NAME,
                    outputs=["out/path/to/output/file"],
                )
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name=_TESTING_SHARD_NAME,
            failure=True,
            tefmocheck_failure=True,
            iteration=0,
            failure_mode={
                "result": "FAIL",
                "failures": [
                    {
                        "name": "goodbye",
                        "result": "FAIL",
                    },
                    {
                        "name": "hello",
                        "result": "FAIL",
                    },
                ],
            },
        )
        # Swarming attempt 1 recovers and passes cleanly (["PASS"] with
        # is_testing_failure_mode=False).
        + api.swarming_retry.trigger_data(
            _TESTING_SHARD_NAME, "611", attempt=1, iteration=1
        )
        + api.swarming_retry.collect_data(
            [
                api.swarming.task_result(
                    id="611",
                    name=_TESTING_SHARD_NAME,
                    outputs=["out/path/to/output/file"],
                )
            ],
            iteration=1,
        )
        + api.testing.test_step_data(
            shard_name=_TESTING_SHARD_NAME,
            failure=False,
            iteration=1,
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        # A hard tefmocheck failure on attempt 0 that passes on attempt 1 is not
        # recorded in shards_with_tefmocheck_failures.
        + api.post_process(
            post_process.PropertyEquals,
            SHARDS_WITH_TEFMOCHECK_FAILURES_PROPERTY,
            [],
        )
        + api.post_process(
            post_process.PropertyEquals,
            FAILURE_MODES_PROPERTY,
            {
                "failures": {
                    "goodbye": {
                        "occurrences": [
                            {
                                "attempt": 0,
                                "primary": False,
                                "shard": _TESTING_SHARD_NAME,
                                "shard_failed": False,
                            }
                        ]
                    },
                    "hello": {
                        "occurrences": [
                            {
                                "attempt": 0,
                                "primary": False,
                                "shard": _TESTING_SHARD_NAME,
                                "shard_failed": False,
                            }
                        ]
                    },
                },
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "failure_modes_output_property_failed_and_truncated",
            status="INFRA_FAILURE",
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            max_attempts=1,
            mock_generate_filtered_files=True,
        )
        + download_step_data()
        + api.swarming_retry.trigger_data(_TESTING_SHARD_NAME, "610", attempt=0)
        + api.swarming_retry.collect_data(
            [
                api.swarming.task_result(
                    id="610",
                    name=_TESTING_SHARD_NAME,
                    outputs=["out/path/to/output/file"],
                )
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name=_TESTING_SHARD_NAME,
            iteration=0,
            tests={"hello": api.testing.TestSpec(status="PASS")},
            failure_mode={
                "category": "infra",
                "result": "FAIL",
                "infra": {"domain": "environment"},
                "failures": [
                    {
                        "name": "pkg_srv_error",
                        "result": "FAIL",
                        "category": "infra",
                        "infra": {"domain": "environment"},
                        "failure_message": "x" * 255 + "🔥",
                    }
                ],
            },
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.post_process(
            post_process.PropertyEquals,
            FAILURE_MODES_PROPERTY,
            {
                "failures": {
                    "pkg_srv_error": {
                        "category": "infra",
                        "infra": {"domain": "environment"},
                        "sample_failure_message": "x" * 255,
                        "occurrences": [
                            {
                                "attempt": 0,
                                "primary": True,
                                "shard": _TESTING_SHARD_NAME,
                                "shard_failed": True,
                            }
                        ],
                    },
                },
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test that the random_test_order_in_shards properties are
    # propagated from the orchestrator build's input to the subbuild's
    # input and from the subbuild's output to the orchestrator build's
    # output. Use different values for those two cases for testing
    # purposes, even though that's not realistic.
    yield (
        api.buildbucket_util.test(
            "random_test_order_in_shards_seed_propagation",
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            mock_generate_filtered_files=True,
            random_test_order_in_shards_seed=123000,
        )
        + api.subbuild.child_build_steps(
            builds=[
                api.subbuild.ci_build_message(
                    builder="builder-subbuild",
                    input_props={"parent_id": "123123"},
                    output_props={
                        "integration-revision-count": 1,
                        "test_orchestration_inputs_digest": "abc",
                        "got_revision": "abcdef",
                        RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY: 456000,
                        RANDOM_TEST_ORDER_IN_SHARDS_FRACTION_PROPERTY: 0.5,
                    },
                    status="SUCCESS",
                )
            ]
        )
        + test_step_data()
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_TEST_ORDER_IN_SHARDS_SEED_PROPERTY,
            456000,
        )
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_TEST_ORDER_IN_SHARDS_FRACTION_PROPERTY,
            0.5,
        )
    )

    # Test that the random_shard_partitioning properties and testsharder_stats
    # are propagated from the orchestrator build's input to the subbuild's
    # input and from the subbuild's output to the orchestrator build's output.
    # Use different values for those two cases for testing purposes, even
    # though that's not realistic.
    yield (
        api.buildbucket_util.test(
            "random_shard_partitioning_seed_propagation",
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            mock_generate_filtered_files=True,
            random_shard_partitioning_seed=123000,
        )
        + api.subbuild.child_build_steps(
            builds=[
                api.subbuild.ci_build_message(
                    builder="builder-subbuild",
                    input_props={"parent_id": "123123"},
                    output_props={
                        "integration-revision-count": 1,
                        "test_orchestration_inputs_digest": "abc",
                        "got_revision": "abcdef",
                        RANDOM_SHARD_PARTITIONING_SEED_PROPERTY: 456000,
                        RANDOM_SHARD_PARTITIONING_FRACTION_PROPERTY: 0.5,
                        api.testsharder.TESTSHARDER_STATS_PROPERTY: {
                            "longest_shard_duration_secs": 120.5,
                            "longest_shard_duration_unrandomized_secs": 100.0,
                            "random_shard_partitioning_jitter_percent": 15,
                        },
                    },
                    status="SUCCESS",
                )
            ]
        )
        + test_step_data()
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_SHARD_PARTITIONING_SEED_PROPERTY,
            456000,
        )
        + api.post_process(
            post_process.PropertyEquals,
            RANDOM_SHARD_PARTITIONING_FRACTION_PROPERTY,
            0.5,
        )
        + api.post_process(
            post_process.PropertyEquals,
            api.testsharder.TESTSHARDER_STATS_PROPERTY,
            {
                "longest_shard_duration_secs": 120.5,
                "longest_shard_duration_unrandomized_secs": 100.0,
                "random_shard_partitioning_jitter_percent": 15,
            },
        )
    )

    yield (
        api.buildbucket_util.test(
            "no_test_exoneration_disables_exoneration",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            mock_generate_filtered_files=True,
        )
        + api.properties(
            **{"$fuchsia/testing": {"exoneration_mode": "ACTIVE"}},
        )
        + api.subbuild.child_build_steps(
            builds=[
                api.subbuild.try_build_message(
                    builder="builder-subbuild",
                    input_props={"parent_id": "123123"},
                    output_props={
                        "integration-revision-count": 1,
                        "test_orchestration_inputs_digest": "abc",
                        "got_revision": "abcdef",
                        "no_test_exoneration": True,
                        "resultdb_sources": {
                            "gitiles_commit": {
                                "host": "foo.googlesource.com",
                                "project": "bar",
                                "commit_hash": "abc123",
                                "ref": "refs/heads/main",
                                "position": 2134,
                            },
                            "changelists": [
                                {
                                    "host": "foo-review.googlesource.com",
                                    "project": "bar",
                                    "change": 12345,
                                    "patchset": 1,
                                }
                            ],
                        },
                    },
                    status="SUCCESS",
                )
            ]
        )
        + test_step_data()
        + api.post_process(
            post_process.DoesNotRunRE,
            r".*write tefmocheck exoneration config.*",
        )
        + api.post_process(
            post_process.PropertiesDoNotContain,
            "exoneration_summary",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "shards_with_mass_failures_included_in_tefmo_property",
            status="FAILURE",
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            max_attempts=1,
            mock_generate_filtered_files=True,
        )
        + download_step_data()
        + api.swarming_retry.trigger_data(_TESTING_SHARD_NAME, "710", attempt=0)
        + api.swarming_retry.collect_data(
            [
                api.swarming.task_result(
                    id="710",
                    name=_TESTING_SHARD_NAME,
                    outputs=["out/path/to/output/file"],
                )
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name=_TESTING_SHARD_NAME,
            iteration=0,
            tests=[f"test_{i}" for i in range(6)],
            failure=True,
        )
        + api.subbuild.child_build_steps(builds=[child_build])
        + api.post_process(
            post_process.PropertyEquals,
            SHARDS_WITH_MASS_FAILURES_PROPERTY,
            [_TESTING_SHARD_NAME],
        )
        + api.post_process(
            post_process.PropertyEquals,
            SHARDS_WITH_TEFMOCHECK_FAILURES_PROPERTY,
            [_TESTING_SHARD_NAME],
        )
        + api.post_process(post_process.DropExpectation)
    )

    def build_with_exoneration_summary(
        base_build: build_pb2.Build,
        *,
        mode: str,
        candidate_tests: list[str],
        would_exonerate_build: bool = False,
    ) -> build_pb2.Build:
        build_copy = build_pb2.Build()
        build_copy.CopyFrom(base_build)
        build_copy.output.properties.update(
            {
                EXONERATION_SUMMARY_PROPERTY: {
                    "mode": mode,
                    "candidate_tests": candidate_tests,
                    "candidate_count": len(candidate_tests),
                    "cap_exceeded": False,
                    "aborted_early": False,
                    "would_exonerate_build": would_exonerate_build,
                }
            }
        )
        return build_copy

    def testing_properties() -> recipe_test_api.TestData:
        return api.properties(
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                    "max_exonerated_tests": 2,
                },
            }
        )

    subbuild_with_active_exoneration = build_with_exoneration_summary(
        subbuild_that_skips_passed_test_shards,
        mode="active",
        candidate_tests=["flaky_test"],
        would_exonerate_build=True,
    )

    yield (
        api.buildbucket_util.test(
            "reused_subbuild_propagates_exoneration",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
        )
        + api.buildbucket.simulated_search_results(
            [previous_build_with_failed_tests],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.subbuild.child_build_steps(
            builds=[subbuild_with_active_exoneration],
            launch_step="run tests reusing previous child build",
            collect_step="run tests reusing previous child build",
        )
        + api.post_process(
            post_process.PropertyEquals,
            EXONERATION_SUMMARY_PROPERTY,
            {
                "mode": "active",
                "candidate_tests": ["flaky_test"],
                "candidate_count": 1,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": True,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "subbuild_passes_through_testing_property",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
        )
        + api.properties(
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                    "max_exonerated_tests": 3,
                },
                "$recipe_engine/led": LedInputProperties(
                    led_run_id="led/user_example.com/abc123",
                ),
            }
        )
        + api.buildbucket.simulated_search_results(
            [previous_build_with_failed_tests],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.subbuild.child_build_steps(
            builds=[subbuild_that_skips_passed_test_shards],
            launch_step="run tests reusing previous child build",
            collect_step="run tests reusing previous child build",
        )
        + api.post_check(
            lambda check, steps: check(
                json.loads(
                    steps["run tests reusing previous child build.schedule"].stdin
                )["requests"][0]["scheduleBuild"]["properties"].get(TESTING_PROPERTY)
                == {
                    "exoneration_mode": "ACTIVE",
                    "max_exonerated_tests": 3,
                }
            )
        )
        + api.post_process(post_process.DropExpectation)
    )

    previous_build_with_active_exoneration = build_with_exoneration_summary(
        previous_build_with_failed_tests,
        mode="active",
        candidate_tests=["test1"],
        would_exonerate_build=False,
    )

    yield (
        api.buildbucket_util.test(
            "cq_retry_preserves_prior_exonerated_tests_within_cap",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            child_build_id=str(previous_child_build_without_run_all_tests.id),
            previous_build_id=str(previous_build_with_active_exoneration.id),
            mock_generate_filtered_files=True,
        )
        + testing_properties()
        + api.buildbucket.simulated_get(
            previous_child_build_without_run_all_tests,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_active_exoneration,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data()
        + api.post_process(
            post_process.PropertyEquals,
            EXONERATION_SUMMARY_PROPERTY,
            {
                "mode": "active",
                "candidate_tests": ["test1"],
                "candidate_count": 1,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": True,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "cq_retry_preserves_prior_exonerated_in_filtered_shard",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            only_run_previously_failed_tests=True,
            child_build_id=str(previous_child_build_without_run_all_tests.id),
            previous_build_id=str(previous_build_with_active_exoneration.id),
        )
        + api.test_filterer.mock_generate_filtered_files(
            skipped_shards=[],
            filtered_task_requests=[
                {
                    "name": _TESTING_SHARD_NAME,
                    "tags": ["test_environment_name:QEMU-x64"],
                    "task_slices": [
                        {
                            "properties": {
                                "dimensions": [
                                    {"key": "pool", "value": "fuchsia.tests"},
                                ],
                            },
                        }
                    ],
                }
            ],
        )
        + testing_properties()
        + api.buildbucket.simulated_get(
            previous_child_build_without_run_all_tests,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_active_exoneration,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data(tests=["fakeTest1"])
        + api.post_process(
            post_process.PropertyEquals,
            EXONERATION_SUMMARY_PROPERTY,
            {
                "mode": "active",
                "candidate_tests": ["test1"],
                "candidate_count": 1,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": True,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    previous_build_with_two_active_exonerations = build_with_exoneration_summary(
        previous_build_with_failed_tests,
        mode="active",
        candidate_tests=["test1", "prior_2"],
        would_exonerate_build=False,
    )

    previous_build_with_filtered_shard_exonerations = build_with_exoneration_summary(
        previous_build_with_failed_tests,
        mode="active",
        candidate_tests=["test1", "test2"],
        would_exonerate_build=False,
    )

    yield (
        api.buildbucket_util.test(
            "cq_retry_drops_prior_exonerated_when_rerun_and_passed_in_filtered_shard",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            child_build_id=str(previous_child_build_without_run_all_tests.id),
            previous_build_id=str(previous_build_with_filtered_shard_exonerations.id),
            mock_generate_filtered_files=True,
        )
        + testing_properties()
        + api.buildbucket.simulated_get(
            previous_child_build_without_run_all_tests,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_filtered_shard_exonerations,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data(tests=["test2"])
        + api.post_process(
            post_process.PropertyEquals,
            EXONERATION_SUMMARY_PROPERTY,
            {
                "mode": "active",
                "candidate_tests": ["test1"],
                "candidate_count": 1,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": True,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "cq_retry_prior_plus_current_exonerations_exceed_cap",
            tryjob=True,
            status="FAILURE",
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            child_build_id=str(previous_child_build_without_run_all_tests.id),
            previous_build_id=str(previous_build_with_two_active_exonerations.id),
            mock_generate_filtered_files=True,
        )
        + testing_properties()
        + api.buildbucket.simulated_get(
            previous_child_build_without_run_all_tests,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_two_active_exonerations,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data(test_status="EXONERATED", tests=["new_flaky"])
        + api.post_process(
            post_process.PropertyEquals,
            EXONERATION_SUMMARY_PROPERTY,
            {
                "mode": "active",
                "candidate_tests": ["new_flaky", "prior_2", "test1"],
                "candidate_count": 3,
                "cap_exceeded": True,
                "aborted_early": False,
                "would_exonerate_build": False,
            },
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"3 tests exonerated in ResultDB \(exceeds max_exonerated_tests=2\)",
        )
        + api.post_process(post_process.DropExpectation)
    )

    previous_build_with_dry_run_exoneration = build_with_exoneration_summary(
        previous_build_with_failed_tests,
        mode="dry_run",
        candidate_tests=["test1"],
        would_exonerate_build=False,
    )

    yield (
        api.buildbucket_util.test(
            "cq_retry_ignores_previous_dry_run_exonerations",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            child_build_id=str(previous_child_build_without_run_all_tests.id),
            previous_build_id=str(previous_build_with_dry_run_exoneration.id),
            mock_generate_filtered_files=True,
        )
        + testing_properties()
        + api.buildbucket.simulated_get(
            previous_child_build_without_run_all_tests,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_dry_run_exoneration,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data()
        + api.post_process(
            post_process.PropertyEquals,
            EXONERATION_SUMMARY_PROPERTY,
            {
                "mode": "active",
                "candidate_tests": [],
                "candidate_count": 0,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": False,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    def expect_cv_reuse_restricted() -> recipe_test_api.TestData:
        return api.post_check(
            lambda check, steps: check(
                post_process.GetBuildProperties(steps)
                .get("$recipe_engine/cv/output", {})
                .get("reusability", {})
                .get("modeAllowlist")
                == [
                    api.cv.DRY_RUN,
                    api.cv.QUICK_DRY_RUN,
                    api.cv.NEW_PATCHSET_RUN,
                    "CQ_MODE_MEGA_DRY_RUN",
                ]
            )
        )

    def expect_cv_reuse_unrestricted() -> recipe_test_api.TestData:
        return api.post_check(
            lambda check, steps: check(
                "$recipe_engine/cv/output" not in post_process.GetBuildProperties(steps)
            )
        )

    yield (
        api.buildbucket_util.test(
            "reused_subbuild_active_exoneration_restricts_cv_reuse",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
        )
        + api.cv(run_mode=api.cv.DRY_RUN)
        + api.buildbucket.simulated_search_results(
            [previous_build_with_failed_tests],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.subbuild.child_build_steps(
            builds=[subbuild_with_active_exoneration],
            launch_step="run tests reusing previous child build",
            collect_step="run tests reusing previous child build",
        )
        + expect_cv_reuse_restricted()
        + api.post_process(post_process.DropExpectation)
    )

    subbuild_with_clean_active_exoneration = build_with_exoneration_summary(
        subbuild_that_skips_passed_test_shards,
        mode="active",
        candidate_tests=[],
        would_exonerate_build=False,
    )

    yield (
        api.buildbucket_util.test(
            "reused_subbuild_clean_pass_does_not_restrict_cv_reuse",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
        )
        + api.cv(run_mode=api.cv.DRY_RUN)
        + api.buildbucket.simulated_search_results(
            [previous_build_with_failed_tests],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.subbuild.child_build_steps(
            builds=[subbuild_with_clean_active_exoneration],
            launch_step="run tests reusing previous child build",
            collect_step="run tests reusing previous child build",
        )
        + expect_cv_reuse_unrestricted()
        + api.post_process(post_process.DropExpectation)
    )

    subbuild_with_dry_run_exoneration = build_with_exoneration_summary(
        subbuild_that_skips_passed_test_shards,
        mode="dry_run",
        candidate_tests=["flaky_test"],
        would_exonerate_build=True,
    )

    yield (
        api.buildbucket_util.test(
            "reused_subbuild_dry_run_exoneration_does_not_restrict_cv_reuse",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
        )
        + api.cv(run_mode=api.cv.DRY_RUN)
        + api.buildbucket.simulated_search_results(
            [previous_build_with_failed_tests],
            step_name="check if building fuchsia can be skipped.buildbucket.search",
        )
        + api.subbuild.child_build_steps(
            builds=[subbuild_with_dry_run_exoneration],
            launch_step="run tests reusing previous child build",
            collect_step="run tests reusing previous child build",
        )
        + expect_cv_reuse_unrestricted()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "active_exoneration_direct_run_restricts_cv_reuse",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            mock_generate_filtered_files=True,
        )
        + api.cv(run_mode=api.cv.DRY_RUN)
        + testing_properties()
        + api.subbuild.child_build_steps(builds=[child_build])
        + test_step_data(test_status="EXONERATED", tests=["flaky_test"])
        + expect_cv_reuse_restricted()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "active_exoneration_direct_run_clean_pass_does_not_restrict_cv_reuse",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            mock_generate_filtered_files=True,
        )
        + api.cv(run_mode=api.cv.DRY_RUN)
        + testing_properties()
        + api.subbuild.child_build_steps(builds=[child_build])
        + test_step_data()
        + expect_cv_reuse_unrestricted()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "cq_retry_active_exoneration_restricts_cv_reuse",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            child_build_id=str(previous_child_build_without_run_all_tests.id),
            previous_build_id=str(previous_build_with_active_exoneration.id),
            mock_generate_filtered_files=True,
        )
        + api.cv(run_mode=api.cv.DRY_RUN)
        + testing_properties()
        + api.buildbucket.simulated_get(
            previous_child_build_without_run_all_tests,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_active_exoneration,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data()
        + expect_cv_reuse_restricted()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "cq_retry_cap_exceeded_does_not_restrict_cv_reuse",
            tryjob=True,
            status="FAILURE",
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            child_build_id=str(previous_child_build_without_run_all_tests.id),
            previous_build_id=str(previous_build_with_two_active_exonerations.id),
            mock_generate_filtered_files=True,
        )
        + api.cv(run_mode=api.cv.DRY_RUN)
        + testing_properties()
        + api.buildbucket.simulated_get(
            previous_child_build_without_run_all_tests,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_two_active_exonerations,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data(test_status="EXONERATED", tests=["new_flaky"])
        + expect_cv_reuse_unrestricted()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "cq_retry_dry_run_exoneration_does_not_restrict_cv_reuse",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            skip_building_fuchsia_on_cq_retry=True,
            skip_test_shards_on_cq_retry=True,
            child_build_id=str(previous_child_build_without_run_all_tests.id),
            previous_build_id=str(previous_build_with_dry_run_exoneration.id),
            mock_generate_filtered_files=True,
        )
        + api.cv(run_mode=api.cv.DRY_RUN)
        + testing_properties()
        + api.buildbucket.simulated_get(
            previous_child_build_without_run_all_tests,
            step_name="build.buildbucket.get",
        )
        + api.buildbucket.simulated_get(
            previous_build_with_dry_run_exoneration,
            step_name="get previously failed test shards.buildbucket.get",
        )
        + test_step_data()
        + expect_cv_reuse_unrestricted()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "active_exoneration_full_run_does_not_restrict_cv_reuse",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            mock_generate_filtered_files=True,
        )
        + api.cv(run_mode=api.cv.FULL_RUN)
        + testing_properties()
        + api.subbuild.child_build_steps(builds=[child_build])
        + test_step_data(test_status="EXONERATED", tests=["flaky_test"])
        + expect_cv_reuse_unrestricted()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "active_exoneration_mega_full_run_does_not_restrict_cv_reuse",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            mock_generate_filtered_files=True,
        )
        + api.cv(run_mode="CQ_MODE_MEGA_FULL_RUN")
        + testing_properties()
        + api.subbuild.child_build_steps(builds=[child_build])
        + test_step_data(test_status="EXONERATED", tests=["flaky_test"])
        + expect_cv_reuse_unrestricted()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "active_exoneration_manual_tryjob_restricts_cv_reuse",
            tryjob=True,
        )
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            mock_generate_filtered_files=True,
        )
        + testing_properties()
        + api.subbuild.child_build_steps(builds=[child_build])
        + test_step_data(test_status="EXONERATED", tests=["flaky_test"])
        + expect_cv_reuse_restricted()
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("use_shared_cache_read_only")
        + properties(
            artifact_gcs_bucket="gcs-bucket",
            mock_generate_filtered_files=True,
            use_shared_cache=True,
            shared_cache_read_only=True,
            cache_key="board=x64/product=core/variants=asan",
        )
        + api.subbuild.mock_live_ci_zones(launch_step="build")
        + api.subbuild.child_build_steps(builds=[child_build])
        + test_step_data()
        + api.post_check(
            lambda check, steps: check(
                json.loads(steps["build.schedule"].stdin)["requests"][0][
                    "scheduleBuild"
                ]["properties"].get("shared_cache_read_only")
                is True
            )
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )
