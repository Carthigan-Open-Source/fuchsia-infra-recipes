# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/dpi",
    "recipe_engine/path",
]


def RunSteps(api):
    api.dpi.upload(
        "upload",
        api.path.start_dir / "build",
        api.dpi.Options(
            repo_hostname="test.fuchsia-update.googleusercontent.com",
            gcs_bucket="discover-cloud.appspot.com",
            manifest_path="path/to/manifest",
        ),
    )

    api.dpi.fetch(
        "fetch",
        api.path.start_dir / "artifact_lock.json",
        api.path.start_dir / "output",
    )


def GenTests(api):
    yield api.test("basic")
