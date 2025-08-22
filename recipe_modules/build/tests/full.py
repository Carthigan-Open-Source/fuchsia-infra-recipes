# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia."""

from __future__ import annotations

from recipe_engine.post_process import DropExpectation
from recipe_engine.recipe_api import Property

from PB.recipes.fuchsia.fuchsia.spec import Fuchsia

DEPS = [
    "fuchsia/artifacts",
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/recipe_testing",
    "fuchsia/release",
    "fuchsia/testing_requests",
    "fuchsia/testsharder",
    "recipe_engine/buildbucket",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/swarming",
]

PROPERTIES = {
    "gcs_bucket": Property(
        kind=str,
        help="GCS bucket for uploading checkout, build, and test results",
        default="###fuchsia-build###",
    ),
    "is_release_version": Property(
        kind=bool,
        help="Whether the triggering commit is a release version.",
        default=False,
    ),
    "extract_artifacts": Property(
        kind=bool, help="Whether to extract the test input artifacts", default=False
    ),
    "sdk_id": Property(kind=str, help="sdk_id to set in GN", default="sdk-id"),
    "incremental": Property(
        kind=bool, help="Whether to build incrementally", default=False
    ),
    "size_diff_ci_bucket": Property(
        kind=str,
        help="CI bucket to use for size diff.",
        default=None,
    ),
    "product_bundle_override": Property(
        kind=str,
        help="Product bundle to run tests against instead of default product.board.",
        default=None,
    ),
}


def RunSteps(
    api,
    gcs_bucket,
    is_release_version,
    extract_artifacts,
    sdk_id,
    incremental,
    size_diff_ci_bucket,
    product_bundle_override,
):
    remote = "https://fuchsia.googlesource.com/integration"

    checkout = api.checkout.fuchsia_with_options(
        manifest="flower",
        remote=remote,
        is_release_version=is_release_version,
    )

    build_results = api.build.with_options(
        checkout,
        fint_params_path="infra/specs/fint-params.textproto",
        incremental=incremental,
        sdk_id=sdk_id,
        artifact_gcs_bucket=gcs_bucket,
        upload_namespace="namespace",
        product_bundle_override=product_bundle_override,
        testsharder_params_path="infra/specs/params.textproto",
        skip_build_if_no_tests=True,
    )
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
    if size_diff_ci_bucket:
        build_results.check_size_creep(
            "https://fuchsia.googlesource.com/integration",
            "basecommit",
            size_diff_ci_bucket,
            gerrit_changes=api.buildbucket.build.input.gerrit_changes,
            size_creep_label="Size-Review",
        )
        build_results.diff_product_size(
            "https://fuchsia.googlesource.com/integration",
            "basecommit",
            size_diff_ci_bucket,
        )
    build_results.report_zbi_size()

    build_results.upload(gcs_bucket=gcs_bucket)

    # Run the testsharder to collect test specifications and shard them.
    shards = api.testsharder.execute(
        "create test shards",
        testsharder_path=build_results.tool("testsharder"),
        build_dir=build_results.build_dir,
        checkout_dir=checkout.root_dir,
        params_file=checkout.root_dir / "params-file",
    )

    if extract_artifacts:
        # Extract and manipulate a TestOrchestrationInputs object for test coverage.
        # artifacts has to be configured before calling task_requests().
        api.artifacts.gcs_bucket = gcs_bucket
        api.artifacts.namespace = "namespace"
        build_results.upload_artifacts(sign_artifacts=True)
        task_requests = api.testing_requests.task_requests(
            shards,
            build_results,
            api.buildbucket.build,
            Fuchsia.Test(
                pool="PLACEHOLDER.POOL",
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


def GenTests(api):
    def test(name, **kwargs):
        return (
            api.buildbucket_util.test(name, **kwargs)
            # Checkout steps aren't particularly relevant to tests for the build
            # module and just clutter up expectation files.
            + api.post_process(DropExpectation, "checkout")
        )

    yield test("default") + api.build.create_shards()

    yield (
        test("default_cq", tryjob=True)
        + api.build.create_shards(with_multipliers=True)
        + api.properties(
            size_diff_ci_bucket="ci", product_bundle_override="other_product.board"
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
        + api.properties(size_diff_ci_bucket="ci")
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
        test("skip_if_unaffected", tryjob=True)
        + api.build.fint_set_artifacts(skip_build=True)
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
        + api.properties(extract_artifacts=True)
        + api.build.create_shards(with_skipped=True)
        + api.build.load_skipped_shards()
    )

    yield (
        test("mac__release_version")
        + api.platform.name("mac")
        + api.properties(is_release_version=True)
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
        + api.properties(extract_artifacts=True)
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
        + api.properties(incremental=True)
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
