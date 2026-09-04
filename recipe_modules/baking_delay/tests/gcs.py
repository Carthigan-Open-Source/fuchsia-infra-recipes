# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine import post_process

DEPS = [
    "fuchsia/baking_delay",
    "fuchsia/gcloud",
    "recipe_engine/buildbucket",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]


def RunSteps(api):
    readonly_override = api.properties.get("readonly_override", None)

    # Test GCS list
    if api.properties.get("test_list", False):
        sentinels = api.baking_delay._list_sentinels("github.com-stedolan-jq")
        api.step.empty(
            "list results",
            step_text=f"Found {len(sentinels)} sentinels. C1: {sentinels.get('C1', 'N/A')}",
        )

    # Test GCS upload
    if api.properties.get("test_upload", False):
        commits = api.properties.get("commits", [])
        api.baking_delay._upload_sentinels(
            "github.com-stedolan-jq", commits, readonly_override
        )


def GenTests(api):
    def build_with_bucket(bucket):
        return api.buildbucket.try_build(
            project="fuchsia",
            bucket=bucket,
            builder="my-builder",
        )

    # Test list sentinels
    yield (
        api.test("list_sentinels_success")
        + build_with_bucket("global.ci")
        + api.properties(test_list=True)
        + api.gcloud.storage_list(
            [
                {
                    "name": "gs://fuchsia-third-party-age/github.com-stedolan-jq/C1",
                    "create_time": "2026-08-28T13:00:00Z",
                    "size": 0,
                },
                # Missing name (should be skipped)
                {
                    "create_time": "2026-08-28T13:00:00Z",
                    "size": 0,
                },
                # Empty commit SHA (should be skipped)
                {
                    "name": "gs://fuchsia-third-party-age/github.com-stedolan-jq/",
                    "create_time": "2026-08-28T13:00:00Z",
                    "size": 0,
                },
            ],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/",
            step_name="list sentinels for github.com-stedolan-jq",
        )
        + api.post_process(
            post_process.StepTextContains,
            "list results",
            ["Found 1 sentinels", "C1: 2026-08-28 13:00:00+00:00"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test list sentinels crash on invalid time
    yield (
        api.test("list_sentinels_invalid_time")
        + build_with_bucket("global.ci")
        + api.properties(test_list=True)
        + api.gcloud.storage_list(
            [
                {
                    "name": "gs://fuchsia-third-party-age/github.com-stedolan-jq/C1",
                    "create_time": "INVALID_TIME",
                    "size": 0,
                },
            ],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/",
            step_name="list sentinels for github.com-stedolan-jq",
        )
        + api.expect_exception("ValueError")
        + api.post_process(post_process.DropExpectation)
    )

    # Test list sentinels in a non-production (read-only) bucket
    yield (
        api.test("list_sentinels_in_try_bucket")
        + build_with_bucket("try")
        + api.properties(test_list=True)
        + api.gcloud.storage_list(
            [
                {
                    "name": "gs://fuchsia-third-party-age/github.com-stedolan-jq/C1",
                    "create_time": "2026-08-28T13:00:00Z",
                    "size": 0,
                },
            ],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/",
            step_name="list sentinels for github.com-stedolan-jq",
        )
        + api.post_process(
            post_process.StepTextContains,
            "list results",
            ["Found 1 sentinels", "C1: 2026-08-28 13:00:00+00:00"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test list sentinels when ledger is uninitialized (no objects matched)
    yield (
        api.test("list_sentinels_no_matches")
        + build_with_bucket("global.ci")
        + api.properties(test_list=True)
        + api.gcloud.storage_list(
            [],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/",
            step_name="list sentinels for github.com-stedolan-jq",
            retcode=1,
        )
        + api.step_data(
            "list sentinels for github.com-stedolan-jq",
            api.raw_io.stream_output_text(
                "ERROR: (gcloud.storage.ls) One or more URLs matched no objects.\n",
                stream="stderr",
            ),
        )
        + api.post_process(
            post_process.StepSuccess,
            "list sentinels for github.com-stedolan-jq",
        )
        + api.post_process(
            post_process.StepTextContains,
            "list sentinels for github.com-stedolan-jq",
            ["No sentinels found (ledger uninitialized)"],
        )
        + api.post_process(
            post_process.StepTextContains,
            "list results",
            ["Found 0 sentinels"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test list sentinels failure (e.g. Permission Denied) -> Should raise InfraFailure
    yield (
        api.test("list_sentinels_permission_denied", status="INFRA_FAILURE")
        + build_with_bucket("global.ci")
        + api.properties(test_list=True)
        + api.gcloud.storage_list(
            [],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/",
            step_name="list sentinels for github.com-stedolan-jq",
            retcode=1,
        )
        + api.step_data(
            "list sentinels for github.com-stedolan-jq",
            api.raw_io.stream_output_text(
                "AccessDeniedException: 403 my-sa does not have storage.objects.list access to...\n",
                stream="stderr",
            ),
        )
        + api.post_process(
            post_process.StepException,
            "list sentinels for github.com-stedolan-jq",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("upload_sentinels_empty")
        + build_with_bucket("global.ci")
        + api.properties(test_upload=True, commits=[])
        + api.post_process(
            post_process.DoesNotRun, "upload sentinels for github.com-stedolan-jq"
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test upload sentinels success
    yield (
        api.test("upload_sentinels_success")
        + build_with_bucket("global.ci")
        + api.properties(test_upload=True, commits=["C1", "C2"])
        + api.post_process(
            post_process.StepCommandContains,
            "upload sentinels for github.com-stedolan-jq",
            ["--no-clobber"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test upload skipped in read-only mode
    yield (
        api.test("upload_sentinels_readonly_skipped")
        + build_with_bucket("try")
        + api.properties(test_upload=True, commits=["C1", "C2"])
        + api.post_process(
            post_process.DoesNotRun, "upload sentinels for github.com-stedolan-jq"
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test upload concurrent write errors: Precondition Failed (file already exists)
    yield (
        api.test("upload_sentinels_precondition_failed")
        + build_with_bucket("global.ci")
        + api.properties(test_upload=True, commits=["C1"])
        + api.step_data(
            "upload sentinels for github.com-stedolan-jq",
            api.raw_io.stream_output_text(
                "At least one of the pre-conditions you specified did not hold. (412 Precondition Failed)",
                stream="stderr",
            ),
            retcode=1,
        )
        + api.post_process(
            post_process.StepWarning, "upload sentinels for github.com-stedolan-jq"
        )
        + api.post_process(
            post_process.StepTextContains,
            "upload sentinels for github.com-stedolan-jq",
            ["concurrent write skipped"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test upload concurrent write errors: Retention Policy Block
    yield (
        api.test("upload_sentinels_retention_blocked")
        + build_with_bucket("global.ci")
        + api.properties(test_upload=True, commits=["C1"])
        + api.step_data(
            "upload sentinels for github.com-stedolan-jq",
            api.raw_io.stream_output_text(
                "gs://fuchsia-third-party-age/github.com-stedolan-jq/C1 is subject to bucket's retention policy and cannot be deleted, overwritten or archived",
                stream="stderr",
            ),
            retcode=1,
        )
        + api.post_process(
            post_process.StepWarning, "upload sentinels for github.com-stedolan-jq"
        )
        + api.post_process(
            post_process.StepTextContains,
            "upload sentinels for github.com-stedolan-jq",
            ["concurrent write skipped"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test upload other failures (e.g. Permission Denied) -> Should raise InfraFailure
    yield (
        api.test("upload_sentinels_permission_denied", status="INFRA_FAILURE")
        + build_with_bucket("global.ci")
        + api.properties(test_upload=True, commits=["C1"])
        + api.step_data(
            "upload sentinels for github.com-stedolan-jq",
            api.raw_io.stream_output_text(
                "AccessDeniedException: 403 my-sa does not have storage.objects.create access to...",
                stream="stderr",
            ),
            retcode=1,
        )
        + api.post_process(
            post_process.StepException, "upload sentinels for github.com-stedolan-jq"
        )
        + api.post_process(post_process.DropExpectation)
    )
