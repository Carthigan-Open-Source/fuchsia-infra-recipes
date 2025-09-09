# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/artifact_versioning",
    "recipe_engine/path",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]


def RunSteps(api):
    api.artifact_versioning.register_version(
        repository="foo-repo",
        previous_version="0.20200101.1.1",
        version="0.20200101.1.2",
        dryrun=False,
    )
    api.artifact_versioning.register_version(
        repository="foo-repo-no-previous-version",
        previous_version=None,
        version="0.20200101.1.2",
        dryrun=False,
    )
    api.artifact_versioning.register_version(
        repository="foo-repo-dryrun",
        previous_version="0.20200101.1.1",
        version="0.20200101.1.2",
        dryrun=True,
    )

    api.artifact_versioning.register_artifact(
        repository="foo-repo",
        version="0.20200101.1.2",
        artifact_src=api.path.cleanup_dir / "path" / "to" / "foo-artifact-src",
        artifact_dest="path/to/foo",
        artifact_tag="cipd_version_tag:0.20200101.1.2",
        dryrun=False,
    )
    api.artifact_versioning.register_artifact(
        repository="foo-repo-dryrun-automocked-metadata",
        version="0.20200101.1.2",
        artifact_src=api.path.cleanup_dir / "path" / "to" / "foo-artifact-src",
        artifact_dest="path/to/foo",
        artifact_tag="cipd_version_tag:0.20200101.1.2",
        dryrun=True,
    )
    api.artifact_versioning.register_artifact(
        repository="foo-repo",
        version="0.20200101.1.2",
        artifact_src=api.path.cleanup_dir
        / "path"
        / "to"
        / "foo-artifact-mismatched-metadata",
        artifact_dest="path/to/foo",
        artifact_tag="cipd_version_tag:0.20200101.1.2",
        dryrun=False,
    )

    bar_version = api.artifact_versioning.get_artifact_version(
        api.path.cleanup_dir / "path" / "to" / "bar-artifact-src"
    )
    api.step.empty(f"bar_version: {bar_version}")


def GenTests(api):
    yield (
        api.test("basic")
        + api.step_data(
            "get artifact metadata",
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
        + api.step_data(
            "get artifact metadata (4)",
            api.raw_io.stream_output_text(
                """{"version_sanitized": "the-correct-bar-version"}"""
            ),
        )
    )

    yield (
        api.test("mismatched-repository", status="INFRA_FAILURE")
        + api.step_data(
            "get artifact metadata (3)",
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
        api.test("mismatched-version", status="INFRA_FAILURE")
        + api.step_data(
            "get artifact metadata (3)",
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
