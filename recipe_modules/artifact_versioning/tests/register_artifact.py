# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/artifact_versioning",
    "recipe_engine/path",
    "recipe_engine/raw_io",
]


def RunSteps(api):
    api.artifact_versioning.register_artifact(
        repository="foo-repo",
        version="0.20200101.1.2",
        artifact_src=api.path.cleanup_dir / "path" / "to" / "foo-artifact-src",
        artifact_dest="path/to/foo",
        artifact_tag="cipd_version_tag:0.20200101.1.2",
        dryrun=False,
    )
    api.artifact_versioning.register_artifact_preflight(
        repository="foo-repo",
        artifact_src=api.path.cleanup_dir / "path" / "to" / "bar-artifact-src",
    )
    # Since we're querying the baz artifact metadata here, the next `register_artifact` shouldn't
    # need to rerun the same `ffx product get-version` command.
    api.artifact_versioning.get_artifact_metadata(
        api.path.cleanup_dir / "path" / "to" / "baz-artifact-src"
    )
    api.artifact_versioning.register_artifact(
        repository="foo-repo-dryrun-automocked-metadata",
        version="automocked-version",
        artifact_src=api.path.cleanup_dir / "path" / "to" / "baz-artifact-src",
        artifact_dest="path/to/foo",
        artifact_tag="cipd_version_tag:automocked-version",
        dryrun=True,
        aliases=["_latest"],
    )


def GenTests(api):
    first_artifact_metadata = api.step_data(
        "get artifact metadata: foo-artifact-src.ffx product get-version foo-artifact-src",
        api.raw_io.stream_output_text(
            """
            {
                "repository_sanitized": "foo-repo",
                "version_sanitized": "0.20200101.1.2",
                "name_sanitized": "foo-artifact"
            }
            """
        ),
    )

    yield api.test("basic") + first_artifact_metadata

    yield (
        api.test("invalid-artifact", status="INFRA_FAILURE")
        + api.step_data(
            "get artifact metadata: foo-artifact-src.ffx product get-version foo-artifact-src",
            stderr=api.raw_io.output_text("Invalid assembly artifact."),
            retcode=1,
        )
    )

    yield (
        api.test("mismatched-repository", status="INFRA_FAILURE")
        + api.step_data(
            "get artifact metadata: foo-artifact-src.ffx product get-version foo-artifact-src",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "mismatched-repository",
                    "version_sanitized": "0.20200101.1.2",
                    "name_sanitized": "foo-artifact-mismatched-repository-metadata"
                }
                """
            ),
        )
    )

    yield (
        api.test("mismatched-repository-preflight", status="INFRA_FAILURE")
        + first_artifact_metadata
        + api.step_data(
            "get artifact metadata: bar-artifact-src.ffx product get-version bar-artifact-src",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "mismatched-preflight-repository",
                    "version_sanitized": "0.20200101.1.2",
                    "name_sanitized": "foo-artifact-mismatched-preflight-repository-metadata"
                }
                """
            ),
        )
    )

    yield (
        api.test("mismatched-version", status="INFRA_FAILURE")
        + api.step_data(
            "get artifact metadata: foo-artifact-src.ffx product get-version foo-artifact-src",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "foo-repo",
                    "version_sanitized": "mismatched-version",
                    "name_sanitized": "foo-artifact-mismatched-version-metadata"
                }
                """
            ),
        )
    )

    # `version` shouldn't be preflight validated, since CQ usually doesn't have a `version` ready.
    yield (
        api.test("arbitrary-version-preflight")
        + first_artifact_metadata
        + api.step_data(
            "get artifact metadata: bar-artifact-src.ffx product get-version bar-artifact-src",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "foo-repo",
                    "version_sanitized": "arbitrary-preflight-version",
                    "name_sanitized": "foo-artifact-arbitrary-preflight-version-metadata"
                }
                """
            ),
        )
    )

    yield (
        api.test("conflicting-artifact-preflight", status="INFRA_FAILURE")
        + first_artifact_metadata
        + api.step_data(
            "get artifact metadata: bar-artifact-src.ffx product get-version bar-artifact-src",
            api.raw_io.stream_output_text(
                """
                {
                    "repository_sanitized": "foo-repo",
                    "version_sanitized": "0.20200101.1.2",
                    "name_sanitized": "foo-artifact"
                }
                """
            ),
        )
    )
