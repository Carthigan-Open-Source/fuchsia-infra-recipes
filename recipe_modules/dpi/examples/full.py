# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/dpi",
    "fuchsia/status_check",
    "recipe_engine/path",
]


def RunSteps(api):
    api.dpi.upload(
        "upload",
        api.path["start_dir"].join("build"),
        api.dpi.Options(
            repo_hostname="test.fuchsia-update.googleusercontent.com",
            gcs_bucket="discover-cloud.appspot.com",
            manifest_path="path/to/manifest",
        ),
    )

    api.dpi.fetch(
        "fetch",
        api.path["start_dir"].join("artifact_lock.json"),
        api.path["start_dir"].join("output"),
    )


def GenTests(api):
    yield api.status_check.test("basic")
