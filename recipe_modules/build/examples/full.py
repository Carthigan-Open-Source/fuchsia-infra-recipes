# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia."""

from recipe_engine.config import List
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/artifacts",
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/recipe_testing",
    "fuchsia/testing_requests",
    "fuchsia/testsharder",
    "recipe_engine/buildbucket",
    "recipe_engine/cipd",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/raw_io",
    "recipe_engine/step",
    "recipe_engine/swarming",
]

PROPERTIES = {
    "gcs_bucket": Property(
        kind=str,
        help="GCS bucket for uploading checkout, build, and test results",
        default="",
    ),
    "artifact_gcs_bucket": Property(
        kind=str,
        help="Artifacts GCS bucket for uploading build results",
        default="artifact_gcs_bucket",
    ),
    "release_branch": Property(
        kind=List(basestring),
        help="The release branch corresponding to the checkout.",
        default=None,
    ),
    "release_version": Property(
        kind=str, help="The release version of the checkout.", default=None
    ),
    "extract_artifacts": Property(
        kind=bool, help="Whether to extract the test input artifacts", default=False
    ),
    "sdk_id": Property(kind=str, help="sdk_id to set in GN", default="sdk-id"),
    "incremental": Property(
        kind=bool, help="Whether to build incrementally", default=False
    ),
}


def RunSteps(
    api,
    gcs_bucket,
    artifact_gcs_bucket,
    release_branch,
    release_version,
    extract_artifacts,
    sdk_id,
    incremental,
):
    checkout_root = api.path["start_dir"]
    checkout = api.checkout.CheckoutResults(
        root_dir=checkout_root,
        snapshot_file=checkout_root.join("snapshot"),
        release_branch=release_branch,
        release_version=release_version,
        source_info={},
    )

    build_results = api.build.with_options(
        checkout,
        fint_params_path="infra/specs/fint-params.textproto",
        gcs_bucket=gcs_bucket,
        incremental=incremental,
        sdk_id=sdk_id,
        stats_gcs_bucket=gcs_bucket,
        upload_namespace="namespace",
    )
    if not build_results:
        assert not api.recipe_testing.enabled
        return

    build_results.calculate_affected_tests()

    build_results.filtered_compdb(["third_party"])
    # Second run should reuse file created by the first run.
    build_results.filtered_compdb(["third_party"])

    # These statements are just for test coverage, so don't lint them.
    # pylint: disable=pointless-statement
    build_results.generated_sources
    build_results.gn_results.zbi_tests
    build_results.authorized_key
    build_results.private_key
    try:
        build_results.tool("does-not-exist", mock_for_tests=False)
    except api.build.NoSuchTool:
        pass
    # pylint: enable=pointless-statement

    try:
        build_results.check_binary_sizes()
    except api.step.StepFailure:
        pass

    build_results.upload_tracing_data(
        gcs_bucket=artifact_gcs_bucket,
        namespace="namespace",
    )
    if gcs_bucket:
        build_results.upload(
            gcs_bucket=gcs_bucket,
            is_release_version=bool(release_version),
        )

    # Run the testsharder to collect test specifications and shard them.
    shards = api.testsharder.execute(
        "create test shards",
        testsharder_path=build_results.tool("testsharder"),
        build_dir=build_results.build_dir,
        tags=[],
    )

    if extract_artifacts:
        # Extract and manipulate a TestOrchestrationInputs object for test coverage.
        # artifacts has to be configured before calling task_requests().
        api.artifacts.gcs_bucket = gcs_bucket
        api.artifacts.namespace = "namespace"
        task_requests = api.testing_requests.task_requests(
            build_results,
            api.buildbucket.build,
            0,
            "DUMMY.POOL",
            shards,
            0,
            0,
            True,
            timeout_secs=0,
        )
        test_orchestration_inputs = (
            api.build.test_orchestration_inputs_from_build_results(
                build_results, task_requests, include_generated_sources=True
            )
        )
        test_orchestration_inputs.isolate()
        api.build.download_test_orchestration_inputs("")
        api.build.test_orchestration_inputs_property_name(False)
        api.build.test_orchestration_inputs_property_name(True)


def GenTests(api):
    def test(name, properties=None, tryjob=False, **kwargs):
        properties = properties or {}
        if not tryjob:
            properties.setdefault("gcs_bucket", "###fuchsia-build###")
        return api.build.test(name, properties=properties, tryjob=tryjob, **kwargs)

    # Test cases that run no tests.
    yield test("default")

    yield test(
        "default_cq",
        tryjob=True,
        with_multipliers=True,
        affected_tests_no_work=False,
    )

    yield test(
        "skip_if_unaffected",
        tryjob=True,
        create_shards=False,
    ) + api.build.fint_set_artifacts(skip_build=True)

    yield test(
        "no_skip_for_integration_change",
        tryjob=True,
        git_repo="https://fuchsia.googlesource.com/integration",
    ) + api.build.fint_set_artifacts(skip_build=True)

    yield test(
        "no_skip_if_recipe_testing_enabled",
        properties={"$fuchsia/recipe_testing": {"enabled": True}},
        tryjob=True,
    ) + api.build.fint_set_artifacts(skip_build=True)

    yield (
        # A subbuild should use the duration file corresponding to its parent
        # builder.
        test("subbuild")
        + api.buildbucket.ci_build(
            project="fuchsia",
            git_repo="https://fuchsia.googlesource.com/fuchsia",
            builder="builder-subbuild",
        )
    )

    # Various property edge cases.
    yield test("mac", properties={}) + api.platform.name("mac")

    yield test(
        "release_with_version",
        properties={"release_version": "0.19700101.0.77"},
    )

    # Test signing a release build_results.
    yield test(
        "release_with_signature",
        properties={"release_version": "0.19700101.0.77"},
    ) + api.step_data(
        "upload build results.run signing script",
        stdout=api.raw_io.output("signature"),
    )

    yield (
        test("fint_set_failure", create_shards=False, status="failure")
        + api.step_data("build.gn gen", retcode=1)
        + api.build.fint_set_artifacts(failure_summary="gen failed")
    )

    yield (
        test("fint_set_unrecognized_failure", create_shards=False, status="failure")
        + api.step_data("build.gn gen", retcode=1)
        + api.build.fint_set_artifacts(failure_summary="")
    )

    yield (
        test(
            "fint_set_unexpected_failure_summary", create_shards=False, status="failure"
        )
        + api.build.fint_set_artifacts(failure_summary="something failed")
    )

    yield (
        test("fint_build_failure", create_shards=False, status="failure")
        + api.step_data("build.ninja", retcode=1)
        + api.build.fint_build_artifacts(failure_summary="build failed")
    )

    yield (
        test("fint_build_timeout", create_shards=False, status="failure")
        + api.step_data("build.ninja", times_out_after=5 * 60 * 60)
    )

    yield (
        test("fint_build_unrecognized_failure", create_shards=False, status="failure")
        + api.step_data("build.ninja", retcode=1)
        + api.build.fint_build_artifacts(failure_summary="")
    )

    yield (
        test(
            "fint_build_unexpected_failure_summary",
            create_shards=False,
            status="failure",
        )
        + api.build.fint_build_artifacts(failure_summary="something failed")
    )

    download_orchestration_inputs = api.testing_requests.task_requests_step_data(
        [api.swarming.example_task_request_jsonish()],
        "download test orchestration inputs.load task requests",
    ) + api.step_data(
        "download test orchestration inputs.load triage sources",
        api.file.read_json(["config.triage", "other/config.triage"]),
    )
    yield test(
        "extract_artifacts",
        properties={"extract_artifacts": True},
    ) + download_orchestration_inputs

    yield (
        test("storage_sparse_too_large")
        + api.path.exists(
            api.path["start_dir"].join("out", "not-default", "filesystem_sizes.json")
        )
        + api.step_data("check binary sizes.size_checker", retcode=1)
    )

    # Test case for generating build traces and bloaty analysis
    yield test("upload_build_metrics") + api.path.exists(
        api.path["start_dir"].join(
            "out", "not-default", "obj", "build", "images", "system.snapshot"
        )
    )

    # Test case for skipping blobstats uploading if the blobstats script fails.
    yield test(
        "blobstats_fails",
        properties={"gcs_bucket": "###fuchsia-build###"},
    ) + api.step_data("upload build results.blobstats", retcode=255)

    yield test(
        "custom_toolchains",
        properties={
            "$fuchsia/build": {
                "clang_toolchain": {
                    "source": "cipd",
                    "version": api.cipd.make_resolved_version(None),
                },
                "gcc_toolchain": {
                    "source": "cipd",
                    "version": api.cipd.make_resolved_version(None),
                },
                "rust_toolchain": {
                    "source": "isolated",
                    "version": "abc123",
                },
            }
        },
    ) + api.build.fint_set_artifacts(use_goma=False)

    yield test(
        "clang_crash_in_fuchsia_and_buildstats_failure",
        status="failure",
        properties={"gcs_bucket": "###fuchsia-build###"},
        create_shards=False,
    ) + api.step_data("build.ninja", retcode=1) + api.step_data(
        "build.upload fuchsia-buildstats.json to ###fuchsia-build###", retcode=1
    )

    yield (
        test("upload_buildstats_failure", create_shards=True)
        + api.step_data(
            "build.upload fuchsia-buildstats.json to ###fuchsia-build###", retcode=1
        )
    )

    # Test incremental build.
    yield test(
        "incremental_build",
        properties={"incremental": True, "experimental.incremental_build": True},
    )

    # Test clean build on builder with incremental builds enabled.
    yield test(
        "clean_build_incremental_builder",
        properties={"incremental": False, "experimental.incremental_build": True},
    )

    # This is just to cover the codepath for handling disparities
    # between the build graph analysis of fint and affected_tests.py.
    # TODO(fxbug.dev/75371): Delete this test case.
    yield (
        test("fint_build_not_affected", tryjob=True)
        + api.build.fint_build_artifacts(build_not_affected=True)
    )
