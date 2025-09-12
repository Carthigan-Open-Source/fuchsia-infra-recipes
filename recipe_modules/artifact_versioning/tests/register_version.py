# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/artifact_versioning",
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


def GenTests(api):
    yield api.test("basic")
