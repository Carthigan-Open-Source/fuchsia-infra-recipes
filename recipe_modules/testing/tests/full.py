# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine.recipe_api import Property

from PB.go.fuchsia.dev.fuchsia.tools.integration.fint.proto import (
    set_artifacts as fint_set_artifacts_pb2,
)
from PB.recipes.fuchsia.fuchsia.spec import Fuchsia

DEPS = [
    "fuchsia/artifacts",
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/testing",
    "fuchsia/testing_requests",
    "fuchsia/testsharder",
    "recipe_engine/buildbucket",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/swarming",
]

PROPERTIES = {
    "gcs_bucket": Property(
        kind=str,
        help="GCS bucket for uploading checkout, build, and test results",
        default="fuchsia_infra",
    ),
    "upload_to_catapult": Property(kind=bool, default=False),
    "max_attempts": Property(
        kind=int,
        help="Passed through to spec field Fuchsia.test.max_attempts",
        default=1,
    ),
    "shards_to_rerun": Property(
        kind=list,
        # kind=list[str],
        help="A list of test shard names representing the subset of test shards that should be reran",
        default=[],
    ),
}


def RunSteps(
    api,
    gcs_bucket,
    upload_to_catapult,
    max_attempts,
    shards_to_rerun,
):
    remote = "https://fuchsia.googlesource.com/integration"
    source_info = [
        {
            "name": "integration",
            "remote": remote,
            "revision": "a491082dc1b632bbcd60ba3618d20b503c2de738",
            "relativePath": "integration",
        },
    ]

    # Intended to be a minimal amount of code to create a valid FuchsiaBuildResults object.
    checkout_root = api.path.start_dir
    checkout = api.checkout.FuchsiaCheckoutResults(
        root_dir=checkout_root,
        project="integration",
        snapshot_file=api.path.start_dir / "snapshot",
        release_branch=None,
        release_version=None,
        source_info=source_info,
        remote=remote,
    )
    build_dir = checkout_root.joinpath("out", "not-default")
    gn_results = api.build.gn_results(
        build_dir,
        fint_set_artifacts=fint_set_artifacts_pb2.SetArtifacts(
            metadata=dict(
                board="boards/x64.gni",
                product="products/core.gni",
            ),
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
        pool="fuchsia.tests",
        default_service_account="default_service_account",
        max_attempts=max_attempts,
        swarming_grace_period_secs=30,
        botanist_grace_period_secs=60,
    )
    spec = Fuchsia(test=test_spec)

    shards = api.testsharder.execute(
        "load test shards",
        "testsharder",
        build_dir,
        checkout_dir=checkout_root,
        params_file=checkout_root / "params-file",
    )
    shards_to_run = [s for s in shards if not s.should_skip]
    task_requests = api.testing_requests.task_requests(
        shards_to_run, build_results, api.buildbucket.build, spec.test
    )

    orchestration_inputs = api.build.test_orchestration_inputs_from_build_results(
        build_results,
        task_requests,
        shards,
    )
    testing_tasks = api.testing.run_test_tasks(
        debug_symbol_url=api.artifacts.debug_symbol_url(),
        orchestration_inputs=orchestration_inputs,
        max_attempts=spec.test.max_attempts,
        retry_task_on_test_failure=False,
        gcs_bucket=gcs_bucket,
        upload_to_catapult=upload_to_catapult,
        shards_to_rerun=shards_to_rerun,
    )

    skipped_shard_results = api.testing.test_results_from_skipped_shards(
        orchestration_inputs.shards
    )

    final_results = [
        task.attempts[-1].test_results
        for task in testing_tasks
        if task.attempts[-1].test_results
    ] + skipped_shard_results

    api.testing.raise_failures(testing_tasks)
    api.testing.passed_test_msg(final_results)


def GenTests(api):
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

    def test_task_data(*shard_names, **kwargs):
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
        api.buildbucket_util.test("test_skipping_previously_passed_test_shards")
        + api.properties(shards_to_rerun=["fuchsia-0000"])
        + api.testsharder.execute(
            "load test shards",
            shards=[
                api.testsharder.shard(
                    name="fuchsia-0000",
                    dimensions=dict(device_type="QEMU"),
                ),
                api.testsharder.shard(
                    name="fuchsia-skipped-0001",
                    dimensions=dict(device_type="QEMU"),
                    summary_if_skipped={"tests": [{"name": "test1", "result": "SKIP"}]},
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
        + api.testing.test_step_data(
            shard_name="fuchsia-0000",
            iteration=0,
        )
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

    # fuchsia-0000 passes the first time.
    # fuchsia-0001 has tests that always fail.
    # fuchsia-0002 always times out.
    # fuchsia-0003 has tests that fail the first time but pass the second time.
    yield (
        api.buildbucket_util.test("mixed_failure", status="FAILURE")
        + api.properties(
            max_attempts=0,  # 0 means default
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
        + api.properties(upload_to_catapult=True)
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
            "launch/collect.0.process results.fuchsia-0000.symbolize syslog.txt",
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

    yield (
        api.buildbucket_util.test(
            "failed_affected_tests_aborts_early", status="FAILURE"
        )
        + api.properties(max_attempts=0)  # 0 means default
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
    )
