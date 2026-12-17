# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.build.tests.full import InputProperties
from PB.recipes.fuchsia.fuchsia.spec import Fuchsia

from RECIPE_MODULES.fuchsia import (
    artifacts as artifacts_module,
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    recipe_testing as recipe_testing_module,
    release as release_module,
    testing_requests as testing_requests_module,
    testsharder as testsharder_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
    swarming as swarming_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifacts: artifacts_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    context: context_module.API
    recipe_testing: recipe_testing_module.API
    step: step_module.API
    testing_requests: testing_requests_module.API
    testsharder: testsharder_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    build: build_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    json: json_module.TEST_API
    path: path_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    release: release_module.TEST_API
    swarming: swarming_module.TEST_API
    testing_requests: testing_requests_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    // GCS bucket for uploading checkout, build, and test results.
    string gcs_bucket = 1;

    // Whether the triggering commit is a release version.
    bool is_release_version = 2;

    // Whether to extract the test input artifacts.
    bool extract_artifacts = 3;

    // sdk_id to set in GN.
    string sdk_id = 4;

    // Whether to build incrementally.
    bool incremental = 5;

    // CI bucket to use for size diff.
    string size_diff_ci_bucket = 6;

    // Product bundle to run tests against instead of default product.board.
    string product_bundle_override = 7;

    // GCS destinations to prioritize in upload_artifacts().
    repeated string priority_upload_destinations = 8;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    gcs_bucket = props.gcs_bucket or "###fuchsia-build###"
    sdk_id = props.sdk_id or "sdk-id"
    remote = "https://fuchsia.googlesource.com/integration"

    checkout = api.checkout.fuchsia_with_options(
        manifest="flower",
        remote=remote,
        is_release_version=props.is_release_version,
    )

    with api.context(
        env={
            "LUCI_CONTEXT": "/path/to/luci_context.json",
            "GCE_METADATA_HOST": "127.0.0.1:8080",
        }
    ):
        try:
            build_results = api.build.with_options(
                checkout,
                fint_params_path="infra/specs/fint-params.textproto",
                incremental=props.incremental,
                sdk_id=sdk_id,
                artifact_gcs_bucket=gcs_bucket,
                upload_namespace="namespace",
                product_bundle_override=props.product_bundle_override,
                testsharder_params_path="infra/specs/params.textproto",
                skip_build_if_no_tests=True,
            )
        finally:
            # Exercise cache_corrupted property for coverage.
            _ = api.build.cache_corrupted
    if not build_results:
        assert not api.recipe_testing.enabled
        return

    # These statements are just for test coverage, so don't lint them.
    # ruff: noqa: B018
    build_results.platform_artifacts
    build_results.boards
    build_results.products
    build_results.board_input_bundle_sets
    build_results.product_input_bundles
    build_results.partitions
    build_results.compdb_path
    build_results.generated_sources
    build_results.gn_results.sdk_archives
    build_results.affected_tests
    build_results.no_work
    build_results.bazel_sdk_path
    build_results.ctf_artifacts
    build_results.rules_fuchsia_path
    build_results.vnames_json_path
    build_results.product_bundle_name
    build_results.package_archives
    build_results.exported_files
    try:
        build_results.tool("does-not-exist", mock_for_tests=False)
    except api.build.NoSuchTool:
        pass

    build_results.cipd_assembly_artifacts(missing_ok=False)

    build_results.report_binary_sizes()
    build_results.check_size_budgets()
    if props.size_diff_ci_bucket:
        build_results.check_size_creep(
            "https://fuchsia.googlesource.com/integration",
            "basecommit",
            props.size_diff_ci_bucket,
            gerrit_changes=api.buildbucket.build.input.gerrit_changes,
            size_creep_label="Size-Review",
        )
        build_results.diff_product_size(
            "https://fuchsia.googlesource.com/integration",
            "basecommit",
            props.size_diff_ci_bucket,
        )
    build_results.report_zbi_size()

    # Run the testsharder to collect test specifications and shard them.
    shards = api.testsharder.execute(
        "create test shards",
        testsharder_path=build_results.tool("testsharder"),
        build_dir=build_results.build_dir,
        checkout_dir=checkout.root_dir,
        params_file=checkout.root_dir / "params-file",
    )

    if props.extract_artifacts:
        # Extract and manipulate a TestOrchestrationInputs object for test coverage.
        # artifacts has to be configured before calling task_requests().
        api.artifacts.gcs_bucket = gcs_bucket
        api.artifacts.namespace = "namespace"

        def on_priority_uploaded() -> None:
            api.step.empty("on priority uploaded")

        build_results.upload_artifacts(
            sign_artifacts=True,
            report_provenance=True,
            priority_destinations=props.priority_upload_destinations,
            on_priority_uploaded=(
                on_priority_uploaded if props.priority_upload_destinations else None
            ),
        )
        task_requests = api.testing_requests.task_requests(
            shards,
            build_results,
            api.buildbucket.build,
            Fuchsia.Test(
                swarming_grace_period_secs=30,
                botanist_grace_period_secs=60,
            ),
        )
        test_orchestration_inputs = (
            api.build.test_orchestration_inputs_from_build_results(
                build_results,
                task_requests,
                shards,
                include_generated_sources=True,
            )
        )
        test_orchestration_inputs.upload()
        api.build.download_test_orchestration_inputs("")
        api.build.test_orchestration_inputs_property_name(False)
        api.build.test_orchestration_inputs_property_name(True)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def test(name: str, **kwargs: Any) -> recipe_test_api.TestData:
        return (
            api.buildbucket_util.test(name, **kwargs)
            # Checkout steps aren't particularly relevant to tests for the build
            # module and just clutter up expectation files.
            + api.post_process(post_process.DropExpectation, "checkout")
        )

    yield (
        test("default")
        + api.path.exists(
            api.path.start_dir / "fuchsia" / "out" / "not-default" / "tests.json"
        )
        + api.build.create_shards()
    )
    yield (
        test("default_cq", tryjob=True)
        + api.build.create_shards(with_multipliers=True)
        + api.properties(
            InputProperties(
                size_diff_ci_bucket="ci", product_bundle_override="other_product.board"
            )
        )
        + api.step_data(
            "check size creep.diff ci",
            api.json.output(
                {
                    "component_diffs": [
                        {
                            "name": "componentA",
                            "baseline_size": 16,
                            "size": 32,
                            "size_diff": 16,
                            "budget": 48,
                            "creep_budget": 8,
                            "budget_exceeded": False,
                            "creep_budget_exceeded": True,
                        },
                    ],
                    "creep_budget_exceeded": True,
                    "baseline_build_id": 123456,
                }
            ),
        )
        + api.step_data(
            "check size creep.get change details",
            api.json.output(
                {
                    "labels": {
                        "Size-Review": {
                            "approved": {
                                "email": "size-approver@google.com",
                            }
                        },
                    },
                }
            ),
        )
    )

    yield (
        test("size_creep_label_not_approved", tryjob=True, status="FAILURE")
        + api.properties(InputProperties(size_diff_ci_bucket="ci"))
        + api.step_data(
            "check size creep.diff ci",
            api.json.output(
                {
                    "component_diffs": [
                        {
                            "name": "componentA",
                            "baseline_size": 16,
                            "size": 32,
                            "size_diff": 16,
                            "budget": 48,
                            "creep_budget": 8,
                            "budget_exceeded": False,
                            "creep_budget_exceeded": True,
                        },
                    ],
                    "creep_budget_exceeded": True,
                    "baseline_build_id": 123456,
                }
            ),
        )
        + api.step_data(
            "check size creep.get change details",
            api.json.output({"labels": {}}),
        )
    )

    yield (
        test("empty_assembly_manifests", tryjob=True)
        + api.build.create_shards()
        + api.properties(InputProperties(size_diff_ci_bucket="ci"))
        + api.step_data(
            "build.read assembly_manifests.json",
            api.file.read_json([]),
        )
        + api.step_data(
            "diff product size.read assembly_manifests.json",
            api.file.read_json([]),
        )
        + api.step_data(
            "check size creep.diff ci",
            api.json.output(
                {
                    "component_diffs": [],
                    "creep_budget_exceeded": False,
                    "baseline_build_id": 123456,
                }
            ),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "diff product size.run product size diff",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("skip_if_unaffected", tryjob=True)
        + api.build.fint_set_artifacts(
            skip_build=True,
            enabled_experiments=["build_exp"],
            experiment_specs=["build_exp:50"],
        )
    )

    yield (
        test(
            "no_skip_for_integration_change",
            tryjob=True,
            repo="integration",
        )
        + api.build.fint_set_artifacts(skip_build=True, metadata=None)
        + api.build.create_shards()
    )

    yield (
        test("no_skip_if_recipe_testing_enabled", tryjob=True)
        + api.properties(**{"$fuchsia/recipe_testing": {"enabled": True}})
        + api.build.fint_set_artifacts(skip_build=True)
        + api.build.create_shards()
    )

    yield (
        # A subbuild should use the duration file corresponding to its parent
        # builder.
        test("subbuild", repo="fuchsia", builder="builder-subbuild")
        + api.build.create_shards()
    )

    yield (
        test("generate_skipped_shards")
        + api.properties(InputProperties(extract_artifacts=True))
        + api.build.create_shards(with_skipped=True)
        + api.build.load_shards()
    )

    yield (
        test("mac__release_version")
        + api.platform.name("mac")
        + api.properties(InputProperties(is_release_version=True))
        + api.build.create_shards()
        + api.release.ref_to_release_version(
            "releases/0.19700101.0.77",
            nesting="checkout.resolve release version",
        )
    )

    yield (
        test("fint_set_failure", status="FAILURE")
        + api.step_data("build.gn gen", retcode=1)
        + api.build.fint_set_artifacts(failure_summary="gen failed")
    )

    yield (
        test("fint_set_unrecognized_failure", status="FAILURE")
        + api.step_data("build.gn gen", retcode=1)
        + api.build.fint_set_artifacts(failure_summary="")
    )

    yield (
        test("fint_set_unexpected_failure_summary", status="FAILURE")
        + api.build.fint_set_artifacts(failure_summary="something failed")
    )

    yield (
        test("fint_build_failure", status="FAILURE")
        + api.step_data("build.ninja", retcode=1)
        + api.build.fint_build_artifacts(
            failure_summary="build failed",
            debug_files=[
                {
                    "path": "[START_DIR]/foo.txt",
                    "upload_dest": "foo.txt",
                }
            ],
        )
    )

    yield (
        test("fint_build_timeout", status="FAILURE")
        + api.step_data("build.ninja", times_out_after=5 * 60 * 60)
        + api.step_data(
            "build.read build metadata json",
            api.file.read_json(
                {
                    "timeout": {
                        "log_dir": "timeout_logs",
                        "snapshots": ["pstree.json"],
                    }
                }
            ),
        )
    )

    yield (
        test("build_timeout_exit_124", status="FAILURE")
        + api.step_data("build.ninja", retcode=124)
        + api.step_data("build.read build metadata json", api.file.read_json({}))
    )

    yield (
        test("build_timeout_with_failure_summary", status="FAILURE")
        + api.step_data("build.ninja", retcode=124)
        + api.build.fint_build_artifacts(
            failure_summary="Fuchsia build failed: exit status 124\n\nActive processes at timeout:\n* [CPU] rustc foo.rs (pid 1001)"
        )
    )

    yield (
        test("build_cancelled_signal_143", status="FAILURE")
        + api.step_data("build.ninja", retcode=143)
    )

    yield (
        test("build_cancelled_with_failure_summary", status="FAILURE")
        + api.step_data("build.ninja", retcode=143)
        + api.build.fint_build_artifacts(
            failure_summary="Fuchsia build cancelled: signal 15\n\nActive processes at timeout:\n* [CPU] rustc foo.rs (pid 1001)"
        )
    )

    yield (
        test("fint_build_unrecognized_failure", status="FAILURE")
        + api.step_data("build.ninja", retcode=1)
        + api.build.fint_build_artifacts(failure_summary="")
    )

    yield (
        test("fint_build_unexpected_failure_summary", status="FAILURE")
        + api.build.fint_build_artifacts(failure_summary="something failed")
    )

    yield (
        test("extract_artifacts")
        + api.properties(InputProperties(extract_artifacts=True))
        + api.testing_requests.task_requests_step_data(
            [api.swarming.example_task_request_jsonish()],
            "download test orchestration inputs.load task requests",
        )
        + api.step_data(
            "download test orchestration inputs.load triage sources",
            api.file.read_json(["config.triage", "other/config.triage"]),
        )
        + api.build.create_shards()
    )

    yield (
        test("build_profile_disk_fallback")
        + api.properties(InputProperties(extract_artifacts=True))
        + api.step_data(
            "build.read build metadata json",
            api.file.read_json(
                {
                    "fint_build_artifacts": "/path/to/artifacts",
                }
            ),
        )
        + api.testing_requests.task_requests_step_data(
            [api.swarming.example_task_request_jsonish()],
            "download test orchestration inputs.load task requests",
        )
        + api.step_data(
            "download test orchestration inputs.load triage sources",
            api.file.read_json(["config.triage", "other/config.triage"]),
        )
        + api.build.create_shards()
    )

    yield (
        test("no_fint_set_artifacts", status="FAILURE")
        + api.step_data("build.gn gen", retcode=1)
        + api.step_data("build.read fint set artifacts", api.file.errno("ENOENT"))
    )

    yield (
        test("no_fint_build_artifacts", status="FAILURE")
        + api.step_data("build.ninja", retcode=1)
        + api.step_data("build.read fint build artifacts", api.file.errno("ENOENT"))
    )

    yield (
        test("fint_build_artifacts_missing_on_success", status="FAILURE")
        + api.step_data("build.read fint build artifacts", api.file.errno("ENOENT"))
    )

    yield (
        test("upload_buildstats_failure")
        + api.step_data(
            "build.upload fuchsia-buildstats.json to ###fuchsia-build###", retcode=1
        )
        + api.step_data(
            "build.upload fuchsia-buildstats.json to ###fuchsia-build### (2)", retcode=1
        )
        + api.step_data(
            "build.upload fuchsia-buildstats.json to ###fuchsia-build### (3)", retcode=1
        )
        + api.build.create_shards()
    )

    yield (
        test("incremental_build", status="FAILURE")
        + api.properties(InputProperties(incremental=True))
        # The incremental cache should be cleared if the build fails.
        + api.step_data("build.ninja", retcode=1)
    )

    yield (
        test("duplicate_tool", status="FAILURE")
        + api.step_data(
            "build.read tool_paths manifest",
            api.file.read_json(
                [
                    {
                        "name": "foo",
                        "cpu": "x64",
                        "os": "linux",
                        "path": "linux_x64/foo",
                    },
                    {
                        "name": "foo",
                        "cpu": "x64",
                        "os": "linux",
                        "path": "linux_x64/other_foo",
                    },
                ]
            ),
        )
    )

    yield (
        test("skip_build_if_no_tests", status="FAILURE")
        + api.step_data(
            "build.read testsharder params",
            api.raw_io.output_text('environment_tags: "value"'),
        )
    )

    yield (
        test("tefmocheck_internal_run", project="turquoise", builder="internal-release")
        + api.properties(InputProperties(extract_artifacts=True))
        + api.step_data(
            "read tefmocheck_rules_manifest",
            api.file.read_json(
                [
                    "../../tools/testing/tefmocheck/check-configs.yaml",
                    "../../vendor/google/tools/testing/tefmocheck/private-check-configs.yaml",
                ]
            ),
        )
        + api.build.create_shards()
    )

    yield (
        test(
            "tefmocheck_public_tryjob",
            tryjob=True,
            project="fuchsia",
            builder="fuchsia-x64",
        )
        + api.properties(InputProperties(extract_artifacts=True))
        + api.step_data(
            "read tefmocheck_rules_manifest",
            api.file.read_json(["../../tools/testing/tefmocheck/check-configs.yaml"]),
        )
        + api.build.create_shards()
    )

    yield (
        test("tefmocheck_empty_manifest_fallback")
        + api.properties(InputProperties(extract_artifacts=True))
        + api.step_data(
            "read tefmocheck_rules_manifest",
            api.file.read_json([]),
        )
        + api.build.create_shards()
    )

    yield (
        test("empty_rbe_metadata")
        + api.step_data(
            "build.read build metadata json",
            api.file.read_json({}),
        )
        + api.build.create_shards()
    )

    yield (
        test("no_build_metadata_json")
        + api.step_data(
            "build.read build metadata json",
            api.file.errno("ENOENT"),
        )
        + api.build.create_shards()
    )

    yield (
        test("resultstore_with_sockets")
        + api.properties(
            InputProperties(extract_artifacts=True),
            **{
                "$fuchsia/rbe": {
                    "instance": "projects/fake-instance/instances/default_instance"
                }
            },
        )
        + api.build.fint_set_artifacts(
            enable_rbe=True,
            build_event_service="resultstore",
        )
        + api.step_data(
            "build.render buildproxywrap config",
            api.json.output(
                [
                    {
                        "name": "bes",
                        "socket_file_name": "bes.sock",
                        "socket_path_env_var": "BES_PROXY_SOCKET",
                    },
                    {
                        "name": "rsclient",
                        "socket_file_name": "rsclient.sock",
                        "socket_path_env_var": "RESULTSTORE_PROXY_SOCKET",
                    },
                    {
                        "name": "RBE",
                        "socket_file_name": "rbe.sock",
                        "socket_path_env_var": "RBE_PROXY_SOCKET",
                    },
                ]
            ),
        )
        + api.build.create_shards()
    )

    yield (test("mac") + api.platform("mac", 64) + api.build.create_shards())

    yield (
        test("mac_no_rbe")
        + api.platform("mac", 64)
        + api.build.fint_set_artifacts(enable_rbe=False, build_event_service="")
        + api.build.create_shards()
    )

    yield (
        test("rbe_only")
        + api.build.fint_set_artifacts(enable_rbe=True)
        + api.step_data(
            "build.render buildproxywrap config",
            api.json.output(
                [
                    {
                        "name": "bes",
                        "socket_file_name": "bes.sock",
                        "socket_path_env_var": "BES_PROXY_SOCKET",
                    },
                    {
                        "name": "RBE",
                        "socket_file_name": "rbe.sock",
                        "socket_path_env_var": "RBE_PROXY_SOCKET",
                    },
                ]
            ),
        )
        + api.build.create_shards()
    )

    yield (
        test("resultstore_only")
        + api.build.fint_set_artifacts(build_event_service="resultstore")
        + api.step_data(
            "build.render buildproxywrap config",
            api.json.output(
                [
                    {
                        "name": "bes",
                        "socket_file_name": "bes.sock",
                        "socket_path_env_var": "BES_PROXY_SOCKET",
                    },
                    {
                        "name": "rsclient",
                        "socket_file_name": "rsclient.sock",
                        "socket_path_env_var": "RESULTSTORE_PROXY_SOCKET",
                    },
                ]
            ),
        )
        + api.build.create_shards()
    )

    yield (
        test("resultstore_no_rbe_with_cas_socket")
        + api.properties(
            InputProperties(extract_artifacts=True),
            **{
                "$fuchsia/rbe": {
                    "instance": "projects/fake-instance/instances/default_instance"
                }
            },
        )
        + api.build.fint_set_artifacts(
            enable_rbe=False,
            build_event_service="resultstore",
        )
        + api.step_data(
            "build.render buildproxywrap config",
            api.json.output(
                [
                    {
                        "name": "bes",
                        "socket_file_name": "bes.sock",
                        "socket_path_env_var": "BES_PROXY_SOCKET",
                    },
                    {
                        "name": "rsclient",
                        "socket_file_name": "rsclient.sock",
                        "socket_path_env_var": "RESULTSTORE_PROXY_SOCKET",
                    },
                    {
                        "name": "RBE",
                        "socket_file_name": "rbe.sock",
                        "socket_path_env_var": "RBE_PROXY_SOCKET",
                    },
                ]
            ),
        )
        + api.build.create_shards()
    )

    yield (
        test("bazel_metadata")
        + api.step_data(
            "build.read build metadata json",
            api.file.read_json(
                {
                    "bazel": {
                        "log_dir": "/path/to/main_build_logs/bazel_logs",
                        "invocations": {
                            "invocation-20261001-143000--uuid": [
                                "bazel_invocation",
                                "command.profile.gz",
                                "invocation.bazelrc",
                            ],
                        },
                    },
                }
            ),
        )
        + api.build.create_shards()
    )

    yield (
        test("rbe_metrics_from_metadata")
        + api.step_data(
            "build.read build metadata json",
            api.file.read_json(
                {
                    "rbe": {
                        "log_dir": "/path/to/reproxy_logs",
                        "diagnostic_logs": {
                            "reproxy.INFO": "/path/to/reproxy_logs/reproxy.INFO",
                        },
                        "metrics_summary": {
                            "execution_statuses": {"all": {"STATUS_CACHE_HIT": 5}},
                            "data_sizes_bytes": {},
                        },
                    }
                }
            ),
        )
        + api.build.create_shards()
    )

    disk_dest = "builds/namespace/product_bundles/core.x64/disk.tar.gz"
    disk_entry = {
        "source": "/path/to/disk.raw",
        "destination": disk_dest,
        "compress": True,
        "signed": True,
        "sparse": True,
        "tar_header": {
            "Format": 8,
            "Name": "disk.raw",
            "Mode": 0o666,
            "Size": 111,
        },
    }
    zbi_entry = {
        "source": "/path/to/fuchsia.zbi",
        "destination": "builds/namespace/images/fuchsia.zbi",
    }

    def assert_priority_split_and_callback_order(check: Any, steps: Any) -> None:
        priority_cmd = steps["upload artifacts.upload priority artifacts"].cmd
        check("-pkey" in priority_cmd)
        priority_manifest = json.loads(
            priority_cmd[priority_cmd.index("-manifest-path") + 1]
        )
        check(priority_manifest == [disk_entry])

        priority_prov_cmd = steps["upload artifacts.report priority provenance"].cmd
        priority_prov_manifest = json.loads(
            priority_prov_cmd[priority_prov_cmd.index("--manifest-path") + 1]
        )
        check(priority_prov_manifest == [disk_entry])

        for step_name in (
            "upload artifacts.verify blobs",
            "upload artifacts.upload",
            "upload artifacts.report provenance",
        ):
            cmd = steps[step_name].cmd
            flag = (
                "--manifest-path"
                if "report provenance" in step_name
                else "-manifest-path"
            )
            manifest = json.loads(cmd[cmd.index(flag) + 1])
            check(manifest == [zbi_entry])

        step_names = list(steps)
        check(
            step_names.index("upload artifacts.upload priority artifacts")
            < step_names.index("upload artifacts.on priority uploaded")
        )
        check(
            step_names.index("upload artifacts.on priority uploaded")
            < step_names.index("upload artifacts.upload")
        )
        check(
            step_names.index("upload artifacts.on priority uploaded")
            < step_names.index("upload artifacts.report priority provenance")
        )

    yield (
        test("priority_upload_destinations")
        + api.properties(
            InputProperties(
                extract_artifacts=True,
                priority_upload_destinations=[disk_dest],
            )
        )
        + api.step_data(
            "upload artifacts.emit artifactory manifest",
            api.json.output([disk_entry, zbi_entry]),
        )
        + api.build.create_shards()
        + api.post_check(assert_priority_split_and_callback_order)
        + api.post_process(post_process.DropExpectation)
    )

    def assert_fallback_callback_after_upload(check: Any, steps: Any) -> None:
        step_names = list(steps)
        check(
            step_names.index("upload artifacts.upload")
            < step_names.index("upload artifacts.on priority uploaded")
        )

    yield (
        test("priority_upload_destinations_empty_manifest")
        + api.properties(
            InputProperties(
                extract_artifacts=True,
                priority_upload_destinations=[disk_dest],
            )
        )
        + api.build.create_shards()
        + api.post_process(
            post_process.DoesNotRun, "upload artifacts.upload priority artifacts"
        )
        + api.post_check(assert_fallback_callback_after_upload)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("priority_upload_destinations_verify_blobs_failure", status="FAILURE")
        + api.properties(
            InputProperties(
                extract_artifacts=True,
                priority_upload_destinations=[disk_dest],
            )
        )
        + api.step_data(
            "upload artifacts.emit artifactory manifest",
            api.json.output([disk_entry, zbi_entry]),
        )
        + api.step_data("upload artifacts.verify blobs", retcode=1)
        + api.build.create_shards()
        + api.post_process(post_process.DoesNotRun, "upload artifacts.upload")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("priority_upload_destinations_priority_failure", status="FAILURE")
        + api.properties(
            InputProperties(
                extract_artifacts=True,
                priority_upload_destinations=[disk_dest],
            )
        )
        + api.step_data(
            "upload artifacts.emit artifactory manifest",
            api.json.output([disk_entry, zbi_entry]),
        )
        + api.step_data("upload artifacts.upload priority artifacts", retcode=1)
        + api.build.create_shards()
        + api.post_process(
            post_process.DoesNotRun, "upload artifacts.on priority uploaded"
        )
        + api.post_process(post_process.DoesNotRun, "upload artifacts.upload")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("priority_upload_destinations_only_priority")
        + api.properties(
            InputProperties(
                extract_artifacts=True,
                priority_upload_destinations=[disk_dest],
            )
        )
        + api.step_data(
            "upload artifacts.emit artifactory manifest",
            api.json.output([disk_entry]),
        )
        + api.build.create_shards()
        + api.post_process(
            post_process.MustRun, "upload artifacts.upload priority artifacts"
        )
        + api.post_process(
            post_process.MustRun, "upload artifacts.on priority uploaded"
        )
        + api.post_process(
            post_process.MustRun, "upload artifacts.report priority provenance"
        )
        + api.post_process(post_process.DoesNotRun, "upload artifacts.verify blobs")
        + api.post_process(post_process.DoesNotRun, "upload artifacts.upload")
        + api.post_process(
            post_process.DoesNotRun, "upload artifacts.report provenance"
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("priority_upload_destinations_empty_manifest_list")
        + api.properties(
            InputProperties(
                extract_artifacts=True,
                priority_upload_destinations=[disk_dest],
            )
        )
        + api.step_data(
            "upload artifacts.emit artifactory manifest",
            api.json.output([]),
        )
        + api.build.create_shards()
        + api.post_process(
            post_process.DoesNotRun, "upload artifacts.upload priority artifacts"
        )
        + api.post_process(post_process.DoesNotRun, "upload artifacts.verify blobs")
        + api.post_process(post_process.DoesNotRun, "upload artifacts.upload")
        + api.post_process(
            post_process.DoesNotRun, "upload artifacts.report provenance"
        )
        + api.post_process(
            post_process.MustRun, "upload artifacts.on priority uploaded"
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("priority_upload_destinations_upload_failure", status="FAILURE")
        + api.properties(
            InputProperties(
                extract_artifacts=True,
                priority_upload_destinations=[disk_dest],
            )
        )
        + api.step_data("upload artifacts.upload", retcode=1)
        + api.build.create_shards()
        + api.post_process(
            post_process.DoesNotRun, "upload artifacts.on priority uploaded"
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("ninja_dependency_cycle_retry_succeeds")
        + api.properties(InputProperties(incremental=True))
        + api.path.exists(
            api.path.start_dir / "fuchsia" / "out" / "not-default" / ".ninja_deps",
            api.path.cleanup_dir / "fint_artifacts_tmp_1" / "build_artifacts.json",
        )
        + api.step_data("build.ninja", retcode=1)
        + api.build.fint_build_artifacts(
            failure_summary="ninja: error: dependency cycle: a -> b -> a"
        )
        + api.step_data(
            "build.read fint build artifacts (2)",
            api.file.read_proto(api.build.fint_build_artifacts_proto()),
        )
        + api.build.create_shards()
        + api.post_process(post_process.MustRun, "build.remove stale .ninja_deps")
        + api.post_process(
            post_process.MustRun, "build.remove stale fint build artifacts"
        )
        + api.post_process(
            post_process.MustRun, "build.ninja (retry without .ninja_deps)"
        )
        + api.post_process(post_process.PropertiesDoNotContain, "build_failed")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("ninja_error_sets_cache_corrupted", status="FAILURE")
        + api.properties(InputProperties(incremental=True))
        + api.step_data("build.ninja", retcode=1)
        + api.build.fint_build_artifacts(failure_summary="ninja: error: bad depfile")
        + api.post_process(post_process.DropExpectation)
    )
