# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.fuchsia.dev.fuchsia.tools.integration.fint.proto import (
    set_artifacts as fint_set_artifacts_pb2,
)
from PB.recipe_modules.fuchsia.testing.tests.full import InputProperties
from PB.recipes.fuchsia.fuchsia.spec import Fuchsia

from RECIPE_MODULES.fuchsia import (
    artifacts as artifacts_module,
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    testing as testing_module,
    testing_requests as testing_requests_module,
    testsharder as testsharder_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
    swarming as swarming_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifacts: artifacts_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    path: path_module.API
    step: step_module.API
    testing: testing_module.API
    testing_requests: testing_requests_module.API
    testsharder: testsharder_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    properties: properties_module.TEST_API
    swarming: swarming_module.TEST_API
    testing: testing_module.TEST_API
    testing_requests: testing_requests_module.TEST_API
    testsharder: testsharder_module.TEST_API


INLINE_PROPERTIES_PROTO = """
import "go.chromium.org/luci/resultdb/proto/v1/common.proto";
import "google/protobuf/struct.proto";

message InputProperties {
    // GCS bucket for uploading checkout, build, and test results.
    string gcs_bucket = 1;

    bool upload_to_catapult = 2;

    // Passed through to spec field Fuchsia.test.max_attempts.
    int32 max_attempts = 3;

    // A list of test shard names representing the subset of test shards that should be reran.
    repeated string shards_to_rerun = 4;

    // A map of test shard names to the subset of tests that should be reran.
    map<string, google.protobuf.ListValue> shard_to_failed_tests = 5;

    // Whether only previously failed tests should be run on this CQ retry.
    bool only_run_previously_failed_tests = 6;

    // Property used within this test only, not in the software-under-test.
    bool log_passed_test_msg = 7;

    // Property used within this test only, not in the software-under-test.
    bool enable_test_of_display_performance_results = 8;

    bool perfcompare = 9;

    repeated string sheriff_rotations = 10;

    luci.resultdb.v1.Sources resultdb_sources = 11;

    int32 runs_per_shard = 12;

    string target_arch = 13;

    // Property used within this test only, not in the software-under-test.
    bool record_shard_to_failed_tests = 14;

    repeated string prior_exonerated_tests = 15;

    repeated string skipped_shard_tests = 16;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    props.gcs_bucket = props.gcs_bucket or "fuchsia_infra"
    props.max_attempts = props.max_attempts or 1
    remote = "https://fuchsia.googlesource.com/integration"

    # Intended to be a minimal amount of code to create a valid FuchsiaBuildResults object.
    checkout_root = api.path.start_dir
    checkout = api.checkout.FuchsiaCheckoutResults(
        root_dir=checkout_root,
        project="integration",
        snapshot_file=api.path.start_dir / "snapshot",
        release_branch=None,
        release_version=None,
        remote=remote,
        base_manifest_revision="abc123",
    )
    build_dir = checkout_root.joinpath("out", "not-default")
    metadata = dict(
        board="boards/x64.gni",
        product="products/core.gni",
        target_arch=props.target_arch or "x64",
    )
    gn_results = api.build.gn_results(
        build_dir,
        fint_set_artifacts=fint_set_artifacts_pb2.SetArtifacts(
            metadata=metadata,
        ),
    )

    build_results = api.build.build_results(
        checkout=checkout,
        build_dir=build_dir,
        gn_results=gn_results,
        images=[{"name": "zircon-a", "type": "zbi", "path": "fuchsia.zbi"}],
    )

    # Configure context of uploaded artifacts for test task construction.
    api.artifacts.gcs_bucket = "fuchsia-artifacts"
    api.artifacts.namespace = str(api.buildbucket.build.id)

    test_spec = Fuchsia.Test(
        default_service_account="default_service_account",
        max_attempts=props.max_attempts,
        swarming_grace_period_secs=30,
        botanist_grace_period_secs=60,
    )

    shards = api.testsharder.execute(
        "load test shards",
        "testsharder",
        build_dir,
        checkout_dir=checkout_root,
        params_file=checkout_root / "params-file",
    )
    shards_to_run = [s for s in shards if not s.should_skip]
    task_requests = api.testing_requests.task_requests(
        shards_to_run, build_results, api.buildbucket.build, test_spec
    )

    orchestration_inputs = api.build.test_orchestration_inputs_from_build_results(
        build_results,
        task_requests,
        shards,
    )
    testing_tasks = api.testing.run_test_tasks(
        debug_symbol_url=api.artifacts.debug_symbol_url(),
        orchestration_inputs=orchestration_inputs,
        max_attempts=props.max_attempts,
        runs_per_shard=props.runs_per_shard or 1,
        retry_task_on_test_failure=False,
        gcs_bucket=props.gcs_bucket,
        upload_to_catapult=props.upload_to_catapult,
        resultdb_sources=props.resultdb_sources
        if props.HasField("resultdb_sources")
        else None,
    )

    skipped_shard_results = api.testing.test_results_from_skipped_shards(
        orchestration_inputs.shards
    )

    final_results = [
        task.attempts[-1].test_results
        for task in testing_tasks
        if task.attempts[-1].test_results
    ] + skipped_shard_results

    msg = api.testing.passed_test_msg(final_results, tasks=testing_tasks)
    if props.log_passed_test_msg:
        api.step.empty("passed_test_msg output", step_text=msg)
    if props.enable_test_of_display_performance_results:
        api.testing.display_performance_results(
            perfcompare_tool_dir=orchestration_inputs.perfcompare,
            results_without_cl=final_results if props.perfcompare else None,
            results_with_cl=final_results,
            runs_per_shard=1,
        )
    metrics = api.testing.testing_metrics(
        testing_tasks,
        prior_exonerated_tests=props.prior_exonerated_tests,
        skipped_shard_tests=props.skipped_shard_tests,
    )
    if props.record_shard_to_failed_tests:
        step = api.step.empty("record shard_to_failed_tests")
        step.presentation.properties["shard_to_failed_tests"] = (
            metrics.shard_to_failed_tests
        )
    api.testing.raise_failures(metrics)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    # For coverage
    api.testing.task_requests_step_data([api.testing.task_request_jsonish(False)], "")

    # TODO(fxb/9784): during mass clean-up, move into into api.testing.test_api.
    test_task_outputs = [
        api.testing_requests.SYSLOG_DIR + "/syslog.txt",
        api.testing_requests.SERIAL_LOG_DIR + "/serial_log.txt",
        # We need something under TEST_RESULTS_DIR_NAME so that the code under
        # test finds summary.json. Because of how we've mocked this,
        # the file doesn't actually need to be named summary.json.
        # TODO(olivernewman): switch to summary.json for clarity.
        api.testing_requests.TEST_RESULTS_DIR_NAME + "/path/to/output_file.txt",
        "benchmark.catapult_json",
        "stdout-and-stderr.txt",
    ]

    def test_task_data(*shard_names: str, **kwargs: Any) -> recipe_test_api.TestData:
        iteration = kwargs.pop("iteration", 0)
        assert not kwargs
        results = []
        step_data = api.step_data(None)
        for idx, name in enumerate(shard_names):
            results.append(
                api.swarming.task_result(
                    id=str(idx), name=name, outputs=test_task_outputs
                )
            )
            step_data += api.testing.test_step_data(shard_name=name)
        step_data += api.testing.task_retry_step_data(results, iteration=iteration)
        return step_data

    yield api.buildbucket_util.test("test_with_no_shards") + api.testsharder.execute(
        "load test shards", shards=[]
    )

    yield (
        api.buildbucket_util.test("test_with_skipped_shards")
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
                api.testsharder.shard(
                    name="fuchsia-0001", dimensions=dict(device_type="NUC")
                ),
                api.testsharder.shard(
                    name="fuchsia-skipped-0001",
                    skippable=True,
                    dimensions=dict(device_type="QEMU"),
                    summary_if_skipped={"tests": [{"name": "test1", "result": "SKIP"}]},
                ),
                api.testsharder.shard(
                    name="fuchsia-skipped-0002",
                    skippable=True,
                    dimensions=dict(device_type="NUC"),
                    summary_if_skipped={"tests": [{"name": "test2", "result": "SKIP"}]},
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="710",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                ),
            ]
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0001",
            iteration=0,
        )
    )

    # Per-shard result-processing steps for the single shard used by the
    # result_processing_test() cases below.
    process_results_prefix = "launch/collect.0.process results.fuchsia-0000"
    resultdb_upload_step = f"{process_results_prefix}.upload to resultdb"
    tefmocheck_step = f"{process_results_prefix}.tefmocheck"
    process_results_exception_step = f"{process_results_prefix}.exception"

    def result_processing_test(name: str) -> recipe_test_api.TestData:
        """Returns a single-shard test whose result processing fails.

        Exceptions raised by Task.process_result() are caught by
        swarming_retry and recorded as a failed attempt, surfaced as that
        attempt's "exception" step. Callers add step data for the failing
        step via summation.
        """
        return (
            api.buildbucket_util.test(name, status="FAILURE")
            + api.testsharder.execute(
                "load test shards",
                shards=[
                    api.testsharder.shard(
                        name="fuchsia-0000",
                        dimensions=dict(device_type="QEMU"),
                    ),
                ],
            )
            + api.testing.task_retry_step_data(
                [
                    api.swarming.task_result(
                        id="610",
                        name="fuchsia-0000",
                        outputs=test_task_outputs,
                    ),
                ]
            )
            + api.testing.test_step_data(shard_name="fuchsia-0000", iteration=0)
            + api.post_process(post_process.MustRun, process_results_exception_step)
        )

    yield (
        result_processing_test("resultdb_upload_timeout")
        + api.step_data(resultdb_upload_step, times_out_after=60 * 60)
        + api.post_process(post_process.StepException, resultdb_upload_step)
        + api.post_process(
            post_process.StepSummaryEquals,
            process_results_exception_step,
            "upload to resultdb timed out after 10m",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        result_processing_test("resultdb_upload_failure")
        + api.step_data(resultdb_upload_step, retcode=1)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        result_processing_test("tefmocheck_timeout")
        + api.step_data(tefmocheck_step, times_out_after=60 * 60)
        + api.post_process(post_process.StepException, tefmocheck_step)
        + api.post_process(
            post_process.StepSummaryEquals,
            process_results_exception_step,
            "tefmocheck timed out after 5m",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        result_processing_test("tefmocheck_failure")
        + api.step_data(tefmocheck_step, retcode=1)
        + api.post_process(post_process.DropExpectation)
    )

    # fuchsia-0000 passes the first time.
    # fuchsia-0001 has tests that always fail.
    # fuchsia-0002 always times out.
    # fuchsia-0003 has tests that fail the first time but pass the second time.
    # fuchsia-0004 (a boot test) and perf:fuchsia-0005 (a perf shard) have
    # regular test failures the first time, and are retried as whole shards.
    yield (
        api.buildbucket_util.test("mixed_failure", status="FAILURE")
        + api.properties(InputProperties(max_attempts=2))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
                api.testsharder.shard(
                    name="fuchsia-0001",
                    dimensions=dict(device_type="NUC"),
                    env_name="NUC-x64",
                ),
                api.testsharder.shard(
                    name="fuchsia-0002",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
                api.testsharder.shard(
                    name="fuchsia-0003",
                    dimensions=dict(device_type="NUC"),
                    env_name="NUC-x64",
                ),
                api.testsharder.shard(
                    name="fuchsia-0004",
                    dimensions=dict(device_type="NUC"),
                    is_boot_test=True,
                    env_name="NUC-x64",
                ),
                api.testsharder.shard(
                    name="perf:fuchsia-0005",
                    dimensions=dict(device_type="NUC"),
                    is_perf=True,
                    env_name="NUC-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="710",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="810",
                    name="fuchsia-0002",
                    state=api.swarming.TaskState.TIMED_OUT,
                    outputs=["serial.txt", "syslog.txt"],
                ),
                api.swarming.task_result(
                    id="910",
                    name="fuchsia-0003",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="1010",
                    name="fuchsia-0004",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="1110",
                    name="perf:fuchsia-0005",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="711",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="811",
                    name="fuchsia-0002",
                    failure=True,
                    outputs=["serial.txt", "syslog.txt"],
                ),
                api.swarming.task_result(
                    id="911",
                    name="fuchsia-0003",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="1011",
                    name="fuchsia-0004",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="1111",
                    name="perf:fuchsia-0005",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=1,
        )
        + api.testing.test_step_data(
            # Test that multiplied shards (where the same test executable is
            # run many times) are handled correctly.
            shard_name="fuchsia-0000",
            tests=[f"foo_test ({int(i + 1)})" for i in range(5)],
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0001",
            failure=True,
            tefmocheck_failure=True,
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0001",
            failure=True,
            tefmocheck_failure=True,
            iteration=1,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0003",
            failure=True,
            tefmocheck_failure=True,
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0003",
            iteration=1,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0004",
            failure=True,
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0004",
            iteration=1,
        )
        + api.testing.test_step_data(
            shard_name="perf:fuchsia-0005",
            failure=True,
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="perf:fuchsia-0005",
            iteration=1,
        )
        + api.post_process(post_process.StepFailure, "failures.fuchsia-0001")
        + api.post_process(post_process.StepFailure, "failures.fuchsia-0002")
        # The perf shard is retried after a regular test failure, and passes.
        + api.post_process(
            post_process.MustRun,
            "launch/collect.1.launch.perf:fuchsia-0005 (attempt 1).trigger",
        )
        + api.post_process(post_process.DoesNotRun, "failures.perf:fuchsia-0005")
        + api.post_process(
            post_process.SummaryMarkdown,
            "2 tests failed:\n\n- `goodbye`\n- `hello`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    multiplied_tests = ["test0"] * 5
    yield (
        api.buildbucket_util.test("single_attempt", status="FAILURE")
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="multiplied:fuchsia-0000",
                    tests=multiplied_tests,
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="multiplied:fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="multiplied:fuchsia-0000",
            failure=True,
            iteration=0,
            tests=multiplied_tests,
        )
    )

    yield (
        api.buildbucket_util.test("upload_to_catapult")
        + api.properties(InputProperties(upload_to_catapult=True))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="Linux",
                    tests=multiplied_tests,
                    # For coverage of non-fuchsia specific code paths.
                    dimensions=dict(os="Linux"),
                    env_name="Linux-x64",
                ),
            ],
        )
        + test_task_data("Linux")
        + api.testing.test_step_data(shard_name="Linux", tests=multiplied_tests)
    )

    yield (
        api.buildbucket_util.test("symbolizer_failure", status="FAILURE")
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.step_data(
            "launch/collect.0.process results.fuchsia-0000.symbolize logs",
            retcode=1,
        )
    )

    tests = [f"test{int(i):02}" for i in range(20)]
    # Ensure that we cover the presentation logic for when a single test fails
    # multiple times.
    tests.append(tests[0])
    yield (
        api.buildbucket_util.test("many_tests_fail", status="FAILURE")
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    tests=tests,
                    dimensions=dict(os="Fuchsia", device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611", name="fuchsia-0000", outputs=test_task_outputs
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            tests=tests,
            iteration=0,
            # Cover the timeout handling code path.
            test_status="ABORT",
        )
    )

    build_limit_tests = [f"test{int(i):02}" for i in range(20)]
    build_limit_shards = [
        api.testsharder.shard(
            name=f"fuchsia-000{i}",
            tests=build_limit_tests,
            dimensions=dict(os="Fuchsia", device_type="QEMU"),
            env_name="QEMU-x64",
        )
        for i in range(6)
    ]
    build_limit_task_results = [
        api.swarming.task_result(
            id=str(800 + i), name=f"fuchsia-000{i}", outputs=test_task_outputs
        )
        for i in range(6)
    ]
    build_limit_step_data = api.testing.task_retry_step_data(
        build_limit_task_results, iteration=0
    )
    for i in range(6):
        build_limit_step_data += api.testing.test_step_data(
            shard_name=f"fuchsia-000{i}",
            tests=build_limit_tests,
            iteration=0,
            failure=True,
        )

    yield (
        api.buildbucket_util.test("exceed_build_test_limit", status="FAILURE")
        + api.testsharder.execute("load test shards", shards=build_limit_shards)
        + build_limit_step_data
    )

    yield (
        api.buildbucket_util.test(
            "failed_affected_tests_aborts_early", status="FAILURE"
        )
        + api.properties(InputProperties(max_attempts=2))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="affected:fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
                api.testsharder.shard(
                    name="fuchsia-0001",
                    dimensions=dict(device_type="NUC"),
                    env_name="NUC-x64",
                ),
                api.testsharder.shard(
                    name="affected:fuchsia-0002",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
                api.testsharder.shard(
                    name="fuchsia-0003",
                    dimensions=dict(device_type="NUC"),
                    env_name="NUC-x64",
                ),
            ],
        )
        # launch all tasks.
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="affected:fuchsia-0000",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="710",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="810",
                    name="affected:fuchsia-0002",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="910",
                    name="fuchsia-0003",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
            collect_iteration=-1,
        )
        # fuchsia-0001 fails with a task failure.
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="710",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                    failure=True,
                ),
            ],
            iteration=-1,
            collect_iteration=0,
        )
        # relaunch failed tasks.
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="711",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=1,
            collect_iteration=-1,
        )
        # affected:fuchsia-0000 fails and fuchsia-0003 passes.
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="affected:fuchsia-0000",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="910",
                    name="fuchsia-0003",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=-1,
            collect_iteration=1,
        )
        # affected:fuchsia-0000 failed with a non-tefmocheck failure, so we
        # don't relaunch.
        # affected:fuchsia-0002 passes. We stop collecting since all
        # affected tasks have completed and one failed after the max
        # attempts.
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="810",
                    name="affected:fuchsia-0002",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=-1,
            collect_iteration=2,
        )
        + api.testing.test_step_data(
            shard_name="affected:fuchsia-0000",
            failure=True,
            iteration=1,
        )
        + api.testing.test_step_data(shard_name="affected:fuchsia-0002", iteration=2)
        + api.testing.test_step_data(
            shard_name="fuchsia-0003", iteration=1, run_count_per_test=2
        )
    )

    yield (
        api.buildbucket_util.test("many_infra_failures", status="INFRA_FAILURE")
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="NUC"),
                    tests=tests,
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="170",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                )
            ]
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            failure=True,
            iteration=0,
            test_status="INFRA_FAIL",
            tefmocheck_failure=True,
            tests=tests,
        )
        + api.post_process(post_process.StepException, "failures.fuchsia-0000")
        + api.post_process(
            post_process.StepSummaryEquals,
            "failures.fuchsia-0000.attempt 0 (fail).and 1 more failing test runs (task limit of 20 reached)",
            "Omitted presenting logs for 1 failing test runs to prevent exceeding build step limits.",
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "20 tests failed:\n\n- `test00` (2 failures)\n- `test01`\n- `test02`\n- `test03`\n- `test04`\n- `test05`\n- `test06`\n- `test07`\n- `test08`\n- `test09`\n- (10 more)",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("single_infra_failure", status="INFRA_FAILURE")
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    tests=multiplied_tests,
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="650",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                )
            ],
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            failure=True,
            iteration=0,
            test_status="INFRA_FAIL",
            tefmocheck_failure=True,
            tests=multiplied_tests,
        )
        + api.post_process(post_process.StepException, "failures.fuchsia-0000")
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 test failed: `test0` (5 failures)",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("exonerated_success", status="FAILURE")
        + api.properties(InputProperties(log_passed_test_msg=True))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                    failure=True,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            test_status="EXONERATED",
            tests=["my_test"],
        )
    )

    yield (
        api.buildbucket_util.test("dev_environment", bucket="global.dev.ci")
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests=["my_test"],
        )
    )
    yield (
        api.buildbucket_util.test("gardened_builder", bucket="global.dev.ci")
        + api.properties(InputProperties(sheriff_rotations=["fuchsia"]))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests=["my_test"],
        )
    )

    # Within a single attempt, an infra failure ("INFRA_FAIL") takes causal
    # precedence over a same-attempt test failure ("FAIL") for coloring the
    # attempt, shard, and overall build as INFRA_FAILURE.
    yield (
        api.buildbucket_util.test(
            "mixed_test_and_infra_failure_single_shard",
            status="INFRA_FAILURE",
        )
        + api.properties(InputProperties(max_attempts=2))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            failure_mode={
                "category": "infra",
                "result": "FAIL",
                "failures": [
                    {
                        "name": "teardown_infra",
                        "result": "FAIL",
                        "category": "infra",
                    }
                ],
            },
            tests={
                "hello": api.testing.TestSpec(status="FAIL"),
                "testing_failure_mode/teardown_infra": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.post_process(post_process.DoesNotRun, "launch/collect.1")
        + api.post_process(post_process.StepException, "failures.fuchsia-0000")
        + api.post_process(
            post_process.StepException,
            "failures.fuchsia-0000.attempt 0 (fail)",
        )
        + api.post_process(
            post_process.StepSummaryEquals,
            "failures.fuchsia-0000.attempt 0 (fail)",
            "infra failure: teardown_infra, 1 test failed",
        )
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 0 (fail).failed: hello",
        )
        + api.post_process(
            post_process.StepException,
            "failures.fuchsia-0000.attempt 0 (fail).failure mode: infra: teardown_infra",
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 infrastructure failure: `teardown_infra`\n\n1 test failed: `hello`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Across independent shards, a confirmed test failure on one shard takes
    # precedence over an infra failure on another shard so the overall build
    # fails with FAILURE rather than wasting a full build retry.
    yield (
        api.buildbucket_util.test(
            "multi_shard_test_and_infra_failure",
            status="FAILURE",
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
                api.testsharder.shard(
                    name="fuchsia-0001",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={"hello": api.testing.TestSpec(status="FAIL")},
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0001",
            iteration=0,
            failure_mode={
                "category": "infra",
                "result": "FAIL",
                "failures": [
                    {
                        "name": "teardown_infra",
                        "result": "FAIL",
                        "category": "infra",
                    }
                ],
            },
            tests={
                "testing_failure_mode/teardown_infra": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.post_process(post_process.StepFailure, "failures.fuchsia-0000")
        + api.post_process(post_process.StepException, "failures.fuchsia-0001")
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 infrastructure failure: `teardown_infra`\n\n1 test failed: `hello`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    def botanist_retry_test(
        name: str,
        attempt_tefmocheck_results: Sequence[str],
        expected_shard_check: Callable[..., Any],
        expected_build_status: str,
    ) -> recipe_test_api.TestData:
        test = (
            api.buildbucket_util.test(name, status=expected_build_status)
            + api.properties(
                InputProperties(max_attempts=len(attempt_tefmocheck_results))
            )
            + api.testsharder.execute(
                "load test shards",
                shards=[
                    api.testsharder.shard(
                        name="fuchsia-0000",
                        dimensions=dict(device_type="QEMU"),
                        env_name="QEMU-x64",
                    ),
                ],
            )
        )
        for i, tefmo_result in enumerate(attempt_tefmocheck_results):
            mode = (
                "testing_failure_mode/teardown_infra"
                if tefmo_result == "INFRA_FAIL"
                else "testing_failure_mode/task_failure"
            )
            attempt_check = (
                post_process.StepException
                if tefmo_result == "INFRA_FAIL"
                else post_process.StepFailure
            )
            test += (
                api.testing.task_retry_step_data(
                    [
                        api.swarming.task_result(
                            id=str(610 + i),
                            name="fuchsia-0000",
                            failure=True,
                            outputs=test_task_outputs,
                        ),
                    ],
                    iteration=i,
                )
                + api.testing.test_step_data(
                    shard_name="fuchsia-0000",
                    iteration=i,
                    tests={
                        mode: api.testing.TestSpec(
                            status=tefmo_result,
                            is_testing_failure_mode=True,
                        ),
                    },
                )
                + api.post_process(
                    attempt_check,
                    f"failures.fuchsia-0000.attempt {i} (fail)",
                )
            )
        failing_test_case = (
            "testing_failure_mode/teardown_infra"
            if expected_build_status == "INFRA_FAILURE"
            else "testing_failure_mode/task_failure"
        )
        return (
            test
            + api.post_process(expected_shard_check, "failures.fuchsia-0000")
            + api.post_process(
                post_process.SummaryMarkdown,
                f"1 test failed: `{failing_test_case}`",
            )
            + api.post_process(post_process.DropExpectation)
        )

    # For standard shards (`retry_to_deflake=False`), in-task `testrunner`
    # retries handle test flakes while task-level `max_attempts > 1` only
    # recovers from transient infra/system glitches. A single non-infra failure
    # (`non_infra_failures_needed=1`) is therefore sufficient to report FAILURE
    # regardless of attempt order, so both `["FAIL", "INFRA_FAIL"]` and
    # `["INFRA_FAIL", "FAIL"]` resolve to FAILURE.
    yield botanist_retry_test(
        "botanist_nonzero_exit_both_fail",
        attempt_tefmocheck_results=["FAIL", "FAIL"],
        expected_shard_check=post_process.StepFailure,
        expected_build_status="FAILURE",
    )
    yield botanist_retry_test(
        "botanist_nonzero_exit_both_infra_fail",
        attempt_tefmocheck_results=["INFRA_FAIL", "INFRA_FAIL"],
        expected_shard_check=post_process.StepException,
        expected_build_status="INFRA_FAILURE",
    )
    yield botanist_retry_test(
        "botanist_nonzero_exit_fail_then_infra_fail",
        attempt_tefmocheck_results=["FAIL", "INFRA_FAIL"],
        expected_shard_check=post_process.StepFailure,
        expected_build_status="FAILURE",
    )
    yield botanist_retry_test(
        "botanist_nonzero_exit_infra_fail_then_fail",
        attempt_tefmocheck_results=["INFRA_FAIL", "FAIL"],
        expected_shard_check=post_process.StepFailure,
        expected_build_status="FAILURE",
    )

    # By contrast, when task-level retries act as the workload's flake-retry
    # budget (`retry_to_deflake=True`, e.g. `is_boot_test=True` or
    # `retry_task_on_test_failure=True` where in-task retries are disabled),
    # `[INFRA_FAIL, test FAIL]` only gave the test 1 healthy run out of
    # `max_attempts=2` (`non_infra_failures_needed=2`), so both shard and build
    # report INFRA_FAILURE.
    yield (
        api.buildbucket_util.test(
            "boot_test_infra_fail_then_test_fail",
            status="INFRA_FAILURE",
        )
        + api.properties(InputProperties(max_attempts=2))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                    is_boot_test=True,
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "testing_failure_mode/teardown_infra": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=1,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=1,
            tests={"hello": api.testing.TestSpec(status="FAIL")},
        )
        + api.post_process(
            post_process.StepException,
            "failures.fuchsia-0000.attempt 0 (fail)",
        )
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 1 (fail)",
        )
        + api.post_process(post_process.StepException, "failures.fuchsia-0000")
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 test failed: `testing_failure_mode/teardown_infra`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # For runs_per_shard > 1 with `retry_to_deflake=True`,
    # `non_infra_failures_needed = max_attempts` verifies that the shard had
    # `max_attempts` healthy failures before reporting FAILURE:
    # - With 1 PASS + 1 INFRA_FAIL + 2 FAIL (needed=2), the shard already failed
    #   2 healthy runs, reporting FAILURE.
    # - With 1 PASS + 2 INFRA_FAIL + 1 FAIL (needed=2), the shard only got 1
    #   healthy run, reporting INFRA_FAILURE.
    yield (
        api.buildbucket_util.test(
            "runs_per_shard_partial_pass_missing_slot_exhausted",
            status="FAILURE",
        )
        + api.properties(InputProperties(runs_per_shard=2, max_attempts=2))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                    is_boot_test=True,
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
            attempt=0,
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
            collect_iteration=1,
            attempt=1,
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="612",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=2,
            attempt=2,
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="613",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=3,
            attempt=3,
        )
        + api.testing.test_step_data(shard_name="fuchsia-0000", iteration=0)
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=1,
            tests={
                "testing_failure_mode/teardown_infra": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=2,
            tests={"hello": api.testing.TestSpec(status="FAIL")},
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=3,
            tests={"hello": api.testing.TestSpec(status="FAIL")},
        )
        + api.post_process(post_process.StepFailure, "failures.fuchsia-0000")
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 test failed: `hello`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "runs_per_shard_partial_pass_with_infra_fail",
            status="INFRA_FAILURE",
        )
        + api.properties(InputProperties(runs_per_shard=2, max_attempts=2))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                    is_boot_test=True,
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
            attempt=0,
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
            collect_iteration=1,
            attempt=1,
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="612",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=2,
            attempt=2,
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="613",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=3,
            attempt=3,
        )
        + api.testing.test_step_data(shard_name="fuchsia-0000", iteration=0)
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=1,
            tests={
                "testing_failure_mode/teardown_infra": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=2,
            tests={
                "testing_failure_mode/teardown_infra": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=3,
            tests={
                "testing_failure_mode/task_failure": api.testing.TestSpec(
                    status="FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.post_process(post_process.StepException, "failures.fuchsia-0000")
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 test failed: `testing_failure_mode/teardown_infra`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # When all initial attempts of a multi-run shard fail with 0 passes, "no
    # futile retries" halts the task immediately. If max_attempts or more
    # healthy failures ran (e.g. 1 INFRA_FAIL + 2 FAIL with runs_per_shard=3,
    # max_attempts=2), those independent healthy failures confirm that the shard
    # is broken, reporting FAILURE rather than being distorted by missing passes.
    yield (
        api.buildbucket_util.test(
            "runs_per_shard_no_futile_retries_confirmed_failure",
            status="FAILURE",
        )
        + api.properties(InputProperties(runs_per_shard=3, max_attempts=2))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                    is_boot_test=True,
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
            attempt=0,
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
            collect_iteration=1,
            attempt=1,
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="612",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
            collect_iteration=2,
            attempt=2,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "testing_failure_mode/teardown_infra": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=1,
            tests={"hello": api.testing.TestSpec(status="FAIL")},
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=2,
            tests={"hello": api.testing.TestSpec(status="FAIL")},
        )
        + api.post_process(post_process.StepFailure, "failures.fuchsia-0000")
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 test failed: `hello`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    def display_performance_results_test(
        name: str,
        *,
        perfcompare: bool = False,
        shard_name: str = "fuchsia-0000",
        extra_output_files: Sequence[str] = (),
    ) -> recipe_test_api.TestData:
        return (
            api.buildbucket_util.test(name)
            + api.properties(
                InputProperties(
                    enable_test_of_display_performance_results=True,
                    perfcompare=perfcompare,
                )
            )
            + api.testsharder.execute(
                "load test shards",
                shards=[
                    api.testsharder.shard(
                        name="fuchsia-skipped-0000",
                        skippable=True,
                        dimensions=dict(device_type="QEMU"),
                        summary_if_skipped={
                            "tests": [{"name": "test1", "result": "SKIP"}]
                        },
                    ),
                    api.testsharder.shard(
                        name=shard_name,
                        dimensions=dict(device_type="QEMU"),
                        env_name="QEMU-x64",
                    ),
                ],
            )
            + api.testing.task_retry_step_data(
                [
                    api.swarming.task_result(
                        id="610",
                        name=shard_name,
                        outputs=test_task_outputs,
                    ),
                ],
                iteration=0,
            )
            + api.testing.test_step_data(
                shard_name=shard_name,
                iteration=0,
                extra_output_files=extra_output_files,
            )
        )

    yield (
        display_performance_results_test(
            "display_performance_results",
            extra_output_files=["results.fuchsiaperf.json"],
        )
        + api.post_process(
            post_process.MustRun,
            "aggregate task outputs into single directory",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "summary of perf test results",
            ["--expected_sample_size=1"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        display_performance_results_test(
            "display_performance_results_freeform_only",
            extra_output_files=["metrics.freeform.json"],
        )
        + api.post_process(
            post_process.MustRun,
            "aggregate task outputs into single directory",
        )
        + api.post_process(
            post_process.MustRun,
            "summary of perf test results",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        display_performance_results_test("display_performance_results_none")
        + api.post_process(post_process.MustRun, "no perf test results produced")
        + api.post_process(
            post_process.DoesNotRun,
            "aggregate task outputs into single directory",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "summary of perf test results",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        display_performance_results_test(
            "display_performance_results_perfcompare",
            perfcompare=True,
            shard_name="multiplied:fuchsia-0000",
            extra_output_files=["results.fuchsiaperf.json"],
        )
        + api.post_process(
            post_process.MustRun,
            'aggregate task outputs into single directory.convert results for "without_cl" revision',
        )
        + api.post_process(
            post_process.MustRun,
            "compare perf test results without and with CL",
        )
        + api.post_process(
            post_process.StepCommandDoesNotContain,
            "compare perf test results without and with CL",
            ["--expected_sample_size=1"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    sample_resultdb_sources = {
        "gitiles_commit": {
            "host": "fuchsia.googlesource.com",
            "project": "integration",
            "ref": "refs/heads/main",
            "commit_hash": "abc123",
            "position": 100,
        },
        "changelists": [
            {
                "host": "fuchsia-review.googlesource.com",
                "project": "fuchsia",
                "change": 123456,
                "patchset": 7,
            },
        ],
    }

    yield (
        api.buildbucket_util.test("exoneration_dry_run", tryjob=True, status="FAILURE")
        + api.properties(
            InputProperties(resultdb_sources=sample_resultdb_sources),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "DRY_RUN",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "my_flaky_test": api.testing.TestSpec(
                    status="FAIL",
                    tags=[{"key": "luci_exoneration_v2_dry_run", "value": "true"}],
                ),
            },
        )
        + api.post_process(
            post_process.StepCommandContains,
            "launch/collect.0.process results.fuchsia-0000.write tefmocheck exoneration config",
            [
                re.compile(
                    r'"luci_analysis_host": "analysis\.api\.luci\.app", '
                    r'"max_exonerated_tests": 5'
                )
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "launch/collect.0.process results.fuchsia-0000.tefmocheck",
            ["-exoneration-config"],
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "dry_run",
                "candidate_tests": ["my_flaky_test"],
                "candidate_count": 1,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": True,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("exoneration_active_within_cap", tryjob=True)
        + api.properties(
            InputProperties(
                resultdb_sources=sample_resultdb_sources,
                record_shard_to_failed_tests=True,
            ),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                    "max_exonerated_tests": 2,
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            test_status="EXONERATED",
            tests=["my_test"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "launch/collect.0.process results.fuchsia-0000.write tefmocheck exoneration config",
            [
                re.compile(
                    r'"luci_analysis_host": "analysis\.api\.luci\.app", '
                    r'"max_exonerated_tests": 2'
                )
            ],
        )
        + api.post_process(
            post_process.MustRun,
            "launch/collect.0.process results.fuchsia-0000.symbolize test failure logs",
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "active",
                "candidate_tests": ["my_test"],
                "candidate_count": 1,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": True,
            },
        )
        + api.post_process(
            post_process.PropertyEquals,
            "shard_to_failed_tests",
            {},
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "exoneration_active_within_cap_retains_failed_tests",
            tryjob=True,
            status="FAILURE",
        )
        + api.properties(
            InputProperties(
                resultdb_sources=sample_resultdb_sources,
                record_shard_to_failed_tests=True,
            ),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                    "max_exonerated_tests": 2,
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
                api.testsharder.shard(
                    name="fuchsia-0001",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "real_fail_0": api.testing.TestSpec(status="FAIL"),
                "flaky_1": api.testing.TestSpec(status="EXONERATED"),
            },
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0001",
            iteration=0,
            tests={
                "flaky_2": api.testing.TestSpec(status="EXONERATED"),
            },
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "active",
                "candidate_tests": ["flaky_1", "flaky_2"],
                "candidate_count": 2,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": False,
            },
        )
        + api.post_process(
            post_process.PropertyEquals,
            "shard_to_failed_tests",
            {
                "fuchsia-0000": ["real_fail_0"],
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "exoneration_active_exceeds_cap", tryjob=True, status="FAILURE"
        )
        + api.properties(
            InputProperties(
                resultdb_sources=sample_resultdb_sources,
                record_shard_to_failed_tests=True,
            ),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                    "max_exonerated_tests": 2,
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
                api.testsharder.shard(
                    name="fuchsia-0001",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            test_status="EXONERATED",
            tests=["test1", "test2"],
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0001",
            iteration=0,
            test_status="EXONERATED",
            tests=["test3"],
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "active",
                "candidate_tests": ["test1", "test2", "test3"],
                "candidate_count": 3,
                "cap_exceeded": True,
                "aborted_early": False,
                "would_exonerate_build": False,
            },
        )
        + api.post_process(
            post_process.PropertyEquals,
            "shard_to_failed_tests",
            {
                "fuchsia-0000": ["test1", "test2"],
                "fuchsia-0001": ["test3"],
            },
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"3 tests exonerated in ResultDB \(exceeds max_exonerated_tests=2\)",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "exoneration_active_exceeds_cap_preserves_per_shard_failed_tests",
            tryjob=True,
            status="FAILURE",
        )
        + api.properties(
            InputProperties(
                resultdb_sources=sample_resultdb_sources,
                record_shard_to_failed_tests=True,
            ),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                    "max_exonerated_tests": 2,
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
                api.testsharder.shard(
                    name="fuchsia-0001",
                    dimensions=dict(device_type="QEMU"),
                ),
                api.testsharder.shard(
                    name="fuchsia-0002",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="612",
                    name="fuchsia-0002",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "real_fail_0": api.testing.TestSpec(status="FAIL"),
                "flaky_1": api.testing.TestSpec(status="EXONERATED"),
                "flaky_2": api.testing.TestSpec(status="EXONERATED"),
            },
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0001",
            iteration=0,
            tests={
                "real_fail_1": api.testing.TestSpec(status="FAIL"),
                "flaky_3": api.testing.TestSpec(status="EXONERATED"),
            },
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0002",
            iteration=0,
            tests={
                "real_fail_2": api.testing.TestSpec(status="FAIL"),
            },
        )
        + api.post_process(
            post_process.PropertyEquals,
            "shard_to_failed_tests",
            {
                "fuchsia-0000": ["flaky_1", "flaky_2", "real_fail_0"],
                "fuchsia-0001": ["flaky_3", "real_fail_1"],
                "fuchsia-0002": ["real_fail_2"],
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("exoneration_skipped_for_non_tryjob")
        + api.properties(
            InputProperties(resultdb_sources=sample_resultdb_sources),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(shard_name="fuchsia-0000", iteration=0)
        + api.post_process(
            post_process.DoesNotRun,
            "launch/collect.0.process results.fuchsia-0000.write tefmocheck exoneration config",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "record exoneration metrics",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "exoneration_skipped_for_multiplied_shard", tryjob=True
        )
        + api.properties(
            InputProperties(resultdb_sources=sample_resultdb_sources),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="multiplied:fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="multiplied:fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="multiplied:fuchsia-0000",
            iteration=0,
        )
        + api.post_process(
            post_process.DoesNotRun,
            "launch/collect.0.process results.multiplied:fuchsia-0000.write tefmocheck exoneration config",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "exoneration_skipped_for_stop_on_failure_shard", tryjob=True
        )
        + api.properties(
            InputProperties(resultdb_sources=sample_resultdb_sources),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000-(1)",
                    tests=[
                        {
                            "name": "my_isolated_multiplied_test",
                            "run_algorithm": "STOP_ON_FAILURE",
                        }
                    ],
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000-(1)",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000-(1)",
            iteration=0,
        )
        + api.post_process(
            post_process.DoesNotRun,
            "launch/collect.0.process results.fuchsia-0000-(1).write tefmocheck exoneration config",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "exoneration_skipped_for_multi_run_shards", tryjob=True
        )
        + api.properties(
            InputProperties(
                runs_per_shard=2,
                resultdb_sources=sample_resultdb_sources,
            ),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
            attempt=0,
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
            collect_iteration=1,
            attempt=1,
        )
        + api.testing.test_step_data(shard_name="fuchsia-0000", iteration=0)
        + api.testing.test_step_data(shard_name="fuchsia-0000", iteration=1)
        + api.post_process(
            post_process.DoesNotRun,
            "launch/collect.0.process results.fuchsia-0000.write tefmocheck exoneration config",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "exoneration_skipped_for_missing_gitiles_commit", tryjob=True
        )
        + api.properties(
            InputProperties(
                resultdb_sources={"changelists": sample_resultdb_sources["changelists"]}
            ),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(shard_name="fuchsia-0000", iteration=0)
        + api.post_process(
            post_process.DoesNotRun,
            "launch/collect.0.process results.fuchsia-0000.write tefmocheck exoneration config",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "record exoneration metrics",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Dirty sources don't list every change applied to the checkout (e.g. a
    # stack of more than 10 changes), so exoneration must stay off.
    yield (
        api.buildbucket_util.test("exoneration_skipped_for_dirty_sources", tryjob=True)
        + api.properties(
            InputProperties(
                resultdb_sources={**sample_resultdb_sources, "is_dirty": True}
            ),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(shard_name="fuchsia-0000", iteration=0)
        + api.post_process(
            post_process.DoesNotRun,
            "launch/collect.0.process results.fuchsia-0000.write tefmocheck exoneration config",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "record exoneration metrics",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "exoneration_dry_run_crashed_shard",
            tryjob=True,
            status="FAILURE",
        )
        + api.properties(
            InputProperties(resultdb_sources=sample_resultdb_sources),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "DRY_RUN",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
                api.testsharder.shard(
                    name="fuchsia-0001",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                    failure=True,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "my_flaky_test": api.testing.TestSpec(
                    status="FAIL",
                    tags=[{"key": "luci_exoneration_v2_dry_run", "value": "true"}],
                ),
            },
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0001",
            iteration=0,
            tests=["passing_test"],
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "dry_run",
                "candidate_tests": ["my_flaky_test"],
                "candidate_count": 1,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": False,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("exoneration_skipped_for_release_branch", tryjob=True)
        + api.properties(
            InputProperties(
                resultdb_sources={
                    "gitiles_commit": {
                        "host": "fuchsia.googlesource.com",
                        "project": "integration",
                        "ref": "refs/heads/releases/f33",
                        "commit_hash": "abc123",
                        "position": 100,
                    },
                    "changelists": sample_resultdb_sources["changelists"],
                }
            ),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "DRY_RUN",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(shard_name="fuchsia-0000", iteration=0)
        + api.post_process(
            post_process.DoesNotRun,
            "launch/collect.0.process results.fuchsia-0000.write tefmocheck exoneration config",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "record exoneration metrics",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "exoneration_error_warning", tryjob=True, status="FAILURE"
        )
        + api.properties(
            InputProperties(resultdb_sources=sample_resultdb_sources),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "DRY_RUN",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            failure=True,
            tests=["my_failed_test"],
            exoneration_error="running rdb rpc: exit status 1",
        )
        + api.post_process(
            post_process.StepWarning,
            "record exoneration metrics",
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "dry_run",
                "candidate_tests": [],
                "candidate_count": 0,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": False,
                "error_shards": ["fuchsia-0000"],
            },
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "exoneration_dry_run_trailing_infra_retry",
            tryjob=True,
            status="FAILURE",
        )
        + api.properties(
            InputProperties(
                resultdb_sources=sample_resultdb_sources,
                max_attempts=2,
            ),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "DRY_RUN",
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "my_flaky_test": api.testing.TestSpec(
                    status="FAIL",
                    tags=[{"key": "luci_exoneration_v2_dry_run", "value": "true"}],
                ),
            },
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=1,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=1,
            tests={
                "testing_failure_mode/teardown_infra": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "dry_run",
                "candidate_tests": ["my_flaky_test"],
                "candidate_count": 1,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": False,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "exoneration_active_duplicate_across_shards",
            tryjob=True,
        )
        + api.properties(
            InputProperties(
                resultdb_sources=sample_resultdb_sources,
                log_passed_test_msg=True,
            ),
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                    "max_exonerated_tests": 2,
                },
            },
        )
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
                api.testsharder.shard(
                    name="fuchsia-0001",
                    dimensions=dict(device_type="QEMU"),
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0001",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "pass_test": api.testing.TestSpec(status="PASS"),
                "shared_flaky_test": api.testing.TestSpec(status="EXONERATED"),
            },
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0001",
            iteration=0,
            test_status="EXONERATED",
            tests=["shared_flaky_test"],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "passed_test_msg output",
            "1 test passed, 1 test exonerated (shared_flaky_test).",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "precluded_tests_not_marked_as_failed",
            status="FAILURE",
        )
        + api.properties(InputProperties())
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "failed_test": api.testing.TestSpec(status="FAIL"),
                "precluded_test": api.testing.TestSpec(
                    status="PRECLUDED", output_dir=""
                ),
            },
        )
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 0 (fail).precluded: precluded_test",
        )
        + api.post_process(
            post_process.StepSummaryEquals,
            "failures.fuchsia-0000.attempt 0 (fail).precluded: precluded_test",
            (
                "//path/to/precluded_test:precluded_test\n\n"
                "Test suite was not executed because the shard stopped early or hit a prior failure/timeout."
            ),
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "2 tests failed:\n\n- `failed_test`\n- `precluded_test`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "precluded_retry_preserves_failed_test",
            status="FAILURE",
        )
        + api.properties(InputProperties())
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            run_count_per_test=2,
            tests={
                "flaky_or_failed_test": api.testing.TestSpec(status="PRECLUDED"),
            },
        )
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 0 (fail).failed: flaky_or_failed_test",
        )
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 0 (fail).precluded: flaky_or_failed_test",
        )
        + api.post_process(
            post_process.StepSummaryEquals,
            "failures.fuchsia-0000.attempt 0 (fail).precluded: flaky_or_failed_test",
            (
                "//path/to/flaky_or_failed_test:flaky_or_failed_test\n\n"
                "Test suite was not executed because the shard stopped early or hit a prior failure/timeout."
            ),
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 test failed: `flaky_or_failed_test` (2 failures)",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "precluded_then_pass_not_flaky",
            status="SUCCESS",
        )
        + api.properties(InputProperties(log_passed_test_msg=True))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            run_count_per_test=2,
            tests={
                "precluded_then_pass_test": api.testing.TestSpec(
                    status="PASS", initial_status="PRECLUDED"
                ),
            },
        )
        + api.post_process(
            post_process.StepTextEquals,
            "passed_test_msg output",
            "1 test passed.",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "precluded_then_pass_across_attempts_not_flaky",
            status="SUCCESS",
        )
        + api.properties(InputProperties(log_passed_test_msg=True, max_attempts=2))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "failed_test": api.testing.TestSpec(status="FAIL"),
                "precluded_test": api.testing.TestSpec(
                    status="PRECLUDED", output_dir=""
                ),
            },
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=1,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=1,
            tests={
                "failed_test": api.testing.TestSpec(status="PASS"),
                "precluded_test": api.testing.TestSpec(status="PASS", output_dir=""),
            },
        )
        + api.post_process(
            post_process.StepTextEquals,
            "passed_test_msg output",
            "2 tests passed, 1 test flaked.",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "precluded_and_failed_in_shard_combinations",
            status="SUCCESS",
        )
        + api.properties(InputProperties(log_passed_test_msg=True))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            run_count_per_test=3,
            tests={
                "precluded_then_fail_then_pass": api.testing.TestSpec(
                    status="PASS",
                    statuses=("PRECLUDED", "FAIL", "PASS"),
                ),
                "fail_then_precluded_then_pass": api.testing.TestSpec(
                    status="PASS",
                    statuses=("FAIL", "PRECLUDED", "PASS"),
                ),
                "only_precluded_then_pass": api.testing.TestSpec(
                    status="PASS",
                    statuses=("PRECLUDED", "PRECLUDED", "PASS"),
                ),
            },
        )
        + api.post_process(
            post_process.StepTextEquals,
            "passed_test_msg output",
            "3 tests passed, 2 tests flaked.",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "precluded_and_failed_across_attempts_combinations",
            status="SUCCESS",
        )
        + api.properties(InputProperties(log_passed_test_msg=True, max_attempts=3))
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                    env_name="QEMU-x64",
                ),
            ],
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="610",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=0,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "precluded_then_fail_then_pass": api.testing.TestSpec(
                    status="PRECLUDED", output_dir=""
                ),
                "fail_then_precluded_then_pass": api.testing.TestSpec(status="FAIL"),
                "only_precluded_then_pass": api.testing.TestSpec(
                    status="PRECLUDED", output_dir=""
                ),
            },
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0000",
                    failure=True,
                    outputs=test_task_outputs,
                ),
            ],
            iteration=1,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=1,
            tests={
                "precluded_then_fail_then_pass": api.testing.TestSpec(status="FAIL"),
                "fail_then_precluded_then_pass": api.testing.TestSpec(
                    status="PRECLUDED", output_dir=""
                ),
                "only_precluded_then_pass": api.testing.TestSpec(
                    status="PRECLUDED", output_dir=""
                ),
            },
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="612",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=2,
            attempt=2,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=2,
            tests={
                "precluded_then_fail_then_pass": api.testing.TestSpec(status="PASS"),
                "fail_then_precluded_then_pass": api.testing.TestSpec(status="PASS"),
                "only_precluded_then_pass": api.testing.TestSpec(
                    status="PASS", output_dir=""
                ),
            },
        )
        + api.post_process(
            post_process.StepTextEquals,
            "passed_test_msg output",
            "3 tests passed, 2 tests flaked.",
        )
        + api.post_process(post_process.DropExpectation)
    )

    def single_qemu_shard_test(
        name: str,
        *,
        status: str = "SUCCESS",
        tryjob: bool = False,
        task_failure: bool = False,
        properties: InputProperties | None = None,
    ) -> recipe_test_api.TestData:
        return (
            api.buildbucket_util.test(name, status=status, tryjob=tryjob)
            + api.properties(properties or InputProperties())
            + api.testsharder.execute(
                "load test shards",
                shards=[
                    api.testsharder.shard(
                        name="fuchsia-0000",
                        dimensions=dict(device_type="QEMU"),
                        env_name="QEMU-x64",
                    ),
                ],
            )
            + api.testing.task_retry_step_data(
                [
                    api.swarming.task_result(
                        id="610",
                        name="fuchsia-0000",
                        failure=task_failure,
                        outputs=test_task_outputs,
                    ),
                ],
                iteration=0,
            )
        )

    def make_failure_mode(
        name: str,
        *,
        category: str = "infra",
        result: str = "FAIL",
        failure_message: str | None = None,
        output_files: Sequence[str] | None = None,
        infra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": name,
            "result": result,
            "category": category,
        }
        if failure_message:
            entry["failure_message"] = failure_message
        if output_files:
            entry["output_files"] = list(output_files)
        mode: dict[str, Any] = {
            "category": category,
            "result": result,
            "failures": [entry],
        }
        if infra:
            entry["infra"] = dict(infra)
            mode["infra"] = dict(infra)
        return mode

    pkg_srv_check = "string_in_log/infra_and_test_std_and_klog.txt/pkg_srv"
    pkg_srv_debug = f"testing_failure_mode/{pkg_srv_check}/debug.txt"
    yield (
        single_qemu_shard_test(
            "failure_mode_infra_dual_write_and_debug_log",
            status="INFRA_FAILURE",
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "hello": api.testing.TestSpec(status="PASS"),
                f"testing_failure_mode/{pkg_srv_check}": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
            failure_mode=make_failure_mode(
                pkg_srv_check,
                category="infra",
                failure_message="[package server] failed to serve",
                output_files=[
                    pkg_srv_debug,
                    "infra_and_test_std_and_klog.txt",
                ],
                infra={"domain": "environment"},
            ),
        )
        + api.step_data(
            f"launch/collect.0.process results.fuchsia-0000.read test logs.read {pkg_srv_debug}",
            api.file.read_text("symbolized debug output"),
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"failures.fuchsia-0000.attempt 0 (fail).failed: testing_failure_mode/{pkg_srv_check}",
        )
        + api.post_process(
            post_process.StepException,
            f"failures.fuchsia-0000.attempt 0 (fail).failure mode: infra: {pkg_srv_check}",
        )
        + api.post_process(
            post_process.StepSummaryEquals,
            "failures.fuchsia-0000.attempt 0 (fail)",
            f"infra failure: {pkg_srv_check}",
        )
        + api.post_process(
            post_process.StepSummaryEquals,
            f"failures.fuchsia-0000.attempt 0 (fail).failure mode: infra: {pkg_srv_check}",
            f"`{pkg_srv_check}`: [package server] failed to serve",
        )
        + api.post_process(
            post_process.LogEquals,
            f"failures.fuchsia-0000.attempt 0 (fail).failure mode: infra: {pkg_srv_check}",
            "debug.txt",
            "symbolized debug output",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "launch/collect.0.process results.fuchsia-0000.upload to resultdb",
            ["--invocation-artifact", pkg_srv_debug],
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            f"1 infrastructure failure: `{pkg_srv_check}`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    ssh_timeout_failure_mode = make_failure_mode(
        "ssh_timeout",
        category="infra_or_system",
        failure_message="botanist ERROR: timed out",
    )

    yield (
        single_qemu_shard_test(
            "failure_mode_infra_or_system_ci",
            status="INFRA_FAILURE",
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={"hello": api.testing.TestSpec(status="PASS")},
            failure_mode=ssh_timeout_failure_mode,
        )
        + api.post_process(
            post_process.StepException,
            "failures.fuchsia-0000.attempt 0 (fail).failure mode: infra_or_system: ssh_timeout",
        )
        + api.post_process(
            post_process.StepSummaryEquals,
            "failures.fuchsia-0000.attempt 0 (fail)",
            "infra failure: ssh_timeout",
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 infrastructure failure: `ssh_timeout`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        single_qemu_shard_test(
            "failure_mode_infra_or_system_tryjob_blocks_exoneration",
            tryjob=True,
            status="FAILURE",
            properties=InputProperties(resultdb_sources=sample_resultdb_sources),
        )
        + api.properties(
            **{
                "$fuchsia/testing": {
                    "exoneration_mode": "ACTIVE",
                },
            }
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={"flaky_test": api.testing.TestSpec(status="EXONERATED")},
            failure_mode=ssh_timeout_failure_mode,
        )
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 0 (fail).failure mode: infra_or_system: ssh_timeout",
        )
        + api.post_process(
            post_process.StepSummaryEquals,
            "failures.fuchsia-0000.attempt 0 (fail)",
            "failure mode: ssh_timeout",
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 task or system failure: `ssh_timeout`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        single_qemu_shard_test(
            "failure_mode_retry_and_flaky_mode",
            properties=InputProperties(max_attempts=2, log_passed_test_msg=True),
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "testing_failure_mode/transient_tool_error": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
            failure_mode=make_failure_mode(
                "transient_tool_error",
                category="infra",
                infra={"domain": "tools"},
            ),
        )
        + api.testing.task_retry_step_data(
            [
                api.swarming.task_result(
                    id="611",
                    name="fuchsia-0000",
                    outputs=test_task_outputs,
                ),
            ],
            iteration=1,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=1,
            tests={"hello": api.testing.TestSpec(status="PASS")},
            failure_mode=make_failure_mode(
                "flake_check",
                category="infra",
                result="FLAKY",
                output_files=[
                    "testing_failure_mode/flake_check/debug.txt",
                    "testing_failure_mode/flake_check/unpresented.txt",
                ],
            ),
        )
        + api.post_process(
            post_process.StepSuccess,
            "flakes.fuchsia-0000.attempt 1 (flake).failure mode: infra: flake_check (flaky)",
        )
        + api.post_process(
            post_process.LogEquals,
            "flakes.fuchsia-0000.attempt 1 (flake).failure mode: infra: flake_check (flaky)",
            "debug.txt (empty)",
            "",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "passed_test_msg output",
            "1 test passed.",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        single_qemu_shard_test(
            "runnable_test_infra_fail",
            status="INFRA_FAILURE",
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            tests={
                "my_test": api.testing.TestSpec(status="INFRA_FAIL"),
            },
        )
        + api.post_process(
            post_process.StepException,
            "failures.fuchsia-0000.attempt 0 (fail).failed: my_test",
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 test failed: `my_test`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        single_qemu_shard_test(
            "legacy_older_branch_infra_failure",
            status="INFRA_FAILURE",
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            failure_mode={},
            tests={
                "testing_failure_mode/fuchsia_unresponsive": api.testing.TestSpec(
                    status="INFRA_FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.post_process(
            post_process.StepException,
            "failures.fuchsia-0000.attempt 0 (fail).failed: testing_failure_mode/fuchsia_unresponsive",
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 test failed: `testing_failure_mode/fuchsia_unresponsive`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        single_qemu_shard_test(
            "synthetic_test_fails_when_failure_mode_pass",
            status="INFRA_FAILURE",
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            failure_mode={"result": "PASS"},
            tests={
                "hello": api.testing.TestSpec(status="FAIL"),
                "synthetic_check": api.testing.TestSpec(
                    status="FAIL",
                    is_testing_failure_mode=True,
                ),
            },
        )
        + api.expect_exception("ValueError")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        single_qemu_shard_test(
            "failure_mode_with_null_failures_field",
            status="FAILURE",
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            failure_mode={"result": "PASS", "failures": None},
            tests={"hello": api.testing.TestSpec(status="FAIL")},
        )
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 0 (fail).failed: hello",
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 test failed: `hello`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        single_qemu_shard_test(
            "failure_mode_fail_with_null_failures_field",
            status="FAILURE",
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            failure_mode={"result": "FAIL", "failures": None},
            tests={"hello": api.testing.TestSpec(status="FAIL")},
        )
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 0 (fail).failed: hello",
        )
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 0 (fail)",
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 task or system failure: `unknown`\n\n1 test failed: `hello`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        single_qemu_shard_test(
            "non_zero_task_exit_uses_failure_mode_for_attempt_failure_reason",
            status="INFRA_FAILURE",
            task_failure=True,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            failure_mode=make_failure_mode("teardown_infra", category="infra"),
            tests={
                "hello": api.testing.TestSpec(status="FAIL"),
            },
        )
        + api.post_process(post_process.StepException, "failures.fuchsia-0000")
        + api.post_process(
            post_process.StepException,
            "failures.fuchsia-0000.attempt 0 (fail)",
        )
        + api.post_process(
            post_process.StepSummaryEquals,
            "failures.fuchsia-0000.attempt 0 (fail)",
            "task failed (infra failure: teardown_infra)",
        )
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 0 (fail).failed: hello",
        )
        + api.post_process(
            post_process.StepException,
            "failures.fuchsia-0000.attempt 0 (fail).failure mode: infra: teardown_infra",
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "1 infrastructure failure: `teardown_infra`\n\n1 test failed: `hello`",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        single_qemu_shard_test(
            "non_zero_task_exit_without_failure_mode_sets_task_failed",
            status="FAILURE",
            task_failure=True,
        )
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
            failure_mode={},
            tests={
                "hello": api.testing.TestSpec(status="PASS"),
            },
        )
        + api.post_process(post_process.StepFailure, "failures.fuchsia-0000")
        + api.post_process(
            post_process.StepFailure,
            "failures.fuchsia-0000.attempt 0 (fail)",
        )
        + api.post_process(
            post_process.StepSummaryEquals,
            "failures.fuchsia-0000.attempt 0 (fail)",
            "task failed",
        )
        + api.post_process(post_process.DropExpectation)
    )

    def variants_test(
        name: str,
        *,
        shard_name: str,
        dimensions: dict[str, str],
        host_cpu: str,
        env_name: str,
        target_arch: str,
        expected_os: str,
        expected_cpu: str,
    ) -> recipe_test_api.TestData:
        return (
            api.buildbucket_util.test(name, tryjob=True)
            + api.properties(
                InputProperties(
                    target_arch=target_arch,
                    resultdb_sources=sample_resultdb_sources,
                ),
                **{
                    "$fuchsia/testing": {
                        "exoneration_mode": "DRY_RUN",
                    },
                },
            )
            + api.testsharder.execute(
                "load test shards",
                shards=[
                    api.testsharder.shard(
                        name=shard_name,
                        dimensions=dimensions,
                        host_cpu=host_cpu,
                        env_name=env_name,
                    ),
                ],
            )
            + api.testing.task_retry_step_data(
                [
                    api.swarming.task_result(
                        id="610",
                        name=shard_name,
                        outputs=test_task_outputs,
                    ),
                ],
                iteration=0,
            )
            + api.testing.test_step_data(shard_name=shard_name, iteration=0)
            + api.post_process(
                post_process.StepCommandContains,
                f"launch/collect.0.process results.{shard_name}.upload to resultdb",
                ["-var", f"cpu:{expected_cpu}", "-var", f"os:{expected_os}"],
            )
            + api.post_process(
                post_process.StepCommandContains,
                f"launch/collect.0.process results.{shard_name}.write tefmocheck exoneration config",
                [
                    re.compile(
                        rf'"variant": \{{[^}}]*"cpu": "{expected_cpu}"[^}}]*"os": "{expected_os}"'
                    )
                ],
            )
            + api.post_process(post_process.DropExpectation)
        )

    yield variants_test(
        "resultdb_variants_target_shard",
        shard_name="fuchsia-0000",
        dimensions={"device_type": "Nelson"},
        host_cpu="x64",
        env_name="Nelson-arm64",
        target_arch="arm64",
        expected_os="fuchsia",
        expected_cpu="arm64",
    )

    yield variants_test(
        "resultdb_variants_host_shard",
        shard_name="Linux",
        dimensions={"os": "Linux"},
        host_cpu="arm64",
        env_name="Linux-x64",
        target_arch="x64",
        expected_os="linux",
        expected_cpu="arm64",
    )

    def exoneration_prior_test(
        name: str,
        *,
        prior_exonerated_tests: Sequence[str],
        skipped_shard_tests: Sequence[str],
        executed_tests: Mapping[str, api.testing.TestSpec] | Sequence[str] = (),
        test_status: str = "PASS",
        record_shard_to_failed_tests: bool = False,
        status: str = "SUCCESS",
    ) -> recipe_test_api.TestData:
        step_kwargs: dict[str, Any] = {}
        if isinstance(executed_tests, Mapping):
            step_kwargs["tests"] = executed_tests
        elif executed_tests:
            step_kwargs["test_status"] = test_status
            step_kwargs["tests"] = list(executed_tests)

        return (
            api.buildbucket_util.test(name, tryjob=True, status=status)
            + api.properties(
                InputProperties(
                    resultdb_sources=sample_resultdb_sources,
                    record_shard_to_failed_tests=record_shard_to_failed_tests,
                    prior_exonerated_tests=prior_exonerated_tests,
                    skipped_shard_tests=skipped_shard_tests,
                ),
                **{
                    "$fuchsia/testing": {
                        "exoneration_mode": "ACTIVE",
                        "max_exonerated_tests": 2,
                    },
                },
            )
            + api.testsharder.execute(
                "load test shards",
                shards=[
                    api.testsharder.shard(
                        name="fuchsia-0000",
                        dimensions=dict(device_type="QEMU"),
                    ),
                ],
            )
            + api.testing.task_retry_step_data(
                [
                    api.swarming.task_result(
                        id="610",
                        name="fuchsia-0000",
                        outputs=test_task_outputs,
                    ),
                ],
                iteration=0,
            )
            + api.testing.test_step_data(
                shard_name="fuchsia-0000",
                iteration=0,
                **step_kwargs,
            )
        )

    yield (
        exoneration_prior_test(
            "exoneration_active_prior_skipped_within_cap",
            prior_exonerated_tests=["prior_1", "prior_2"],
            skipped_shard_tests=["prior_1", "prior_2"],
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "active",
                "candidate_tests": ["prior_1", "prior_2"],
                "candidate_count": 2,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": True,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        exoneration_prior_test(
            "exoneration_active_prior_filtered_out_retained",
            prior_exonerated_tests=["prior_1"],
            skipped_shard_tests=[],
            executed_tests={"other_fail": api.testing.TestSpec(status="PASS")},
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "active",
                "candidate_tests": ["prior_1"],
                "candidate_count": 1,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": True,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        exoneration_prior_test(
            "exoneration_active_prior_and_current_exceeds_cap",
            prior_exonerated_tests=["prior_1", "prior_2"],
            skipped_shard_tests=["prior_1", "prior_2"],
            executed_tests=["new_flaky"],
            test_status="EXONERATED",
            record_shard_to_failed_tests=True,
            status="FAILURE",
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "active",
                "candidate_tests": ["new_flaky", "prior_1", "prior_2"],
                "candidate_count": 3,
                "cap_exceeded": True,
                "aborted_early": False,
                "would_exonerate_build": False,
            },
        )
        + api.post_process(
            post_process.PropertyEquals,
            "shard_to_failed_tests",
            {
                "fuchsia-0000": ["new_flaky"],
            },
        )
        + api.post_process(
            post_process.SummaryMarkdownRE,
            r"3 tests exonerated in ResultDB \(exceeds max_exonerated_tests=2\)",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        exoneration_prior_test(
            "exoneration_active_prior_rerun_and_passed_dropped",
            prior_exonerated_tests=["prior_1", "prior_2"],
            skipped_shard_tests=["prior_2"],
            executed_tests={
                "prior_1": api.testing.TestSpec(status="PASS"),
                "new_flaky": api.testing.TestSpec(status="EXONERATED"),
            },
        )
        + api.post_process(
            post_process.PropertyEquals,
            "exoneration_summary",
            {
                "mode": "active",
                "candidate_tests": ["new_flaky", "prior_2"],
                "candidate_count": 2,
                "cap_exceeded": False,
                "aborted_early": False,
                "would_exonerate_build": True,
            },
        )
        + api.post_process(post_process.DropExpectation)
    )
