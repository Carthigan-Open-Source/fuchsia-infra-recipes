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
        "test.fuchsia-update.googleusercontent.com",
        "discover-cloud.appspot.com",
        api.path["start_dir"].join("build"),
        api.path["start_dir"].join("build").join("manifest.json"),
        api.path["start_dir"].join("build").join("access_token"),
    )


def GenTests(api):
    yield api.status_check.test("basic")
