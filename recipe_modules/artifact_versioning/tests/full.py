# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/artifact_versioning",
    "fuchsia/release",
]


def RunSteps(api):
    ReleaseVersion = api.release.ReleaseVersion.from_string

    api.artifact_versioning.register_version(
        project="foo-repo",
        previous_version=ReleaseVersion("0.20200101.1.1"),
        version=ReleaseVersion("0.20200101.1.2"),
        dryrun=False,
    )
    api.artifact_versioning.register_version(
        project="foo-repo-no-previous-version",
        previous_version=None,
        version=ReleaseVersion("0.20200101.1.2"),
        dryrun=False,
    )
    api.artifact_versioning.register_version(
        project="foo-repo-dryrun",
        previous_version=ReleaseVersion("0.20200101.1.1"),
        version=ReleaseVersion("0.20200101.1.2"),
        dryrun=True,
    )

    api.artifact_versioning.register_artifact(
        project="foo-repo",
        version=ReleaseVersion("0.20200101.1.2"),
        artifact_name="foo-artifact",
        artifact_path="path/to/foo",
        dryrun=False,
    )
    api.artifact_versioning.register_artifact(
        project="foo-repo-dryrun",
        version=ReleaseVersion("0.20200101.1.2"),
        artifact_name="foo-artifact",
        artifact_path="path/to/foo",
        dryrun=True,
    )


def GenTests(api):
    yield api.test("basic")
