# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/bundle_fetcher",
    "fuchsia/status_check",
    "recipe_engine/path",
]


def RunSteps(api):
    api.bundle_fetcher.download(
        [123, 345], "bucket", api.path["start_dir"].join("out_dir")
    )


def GenTests(api):
    yield api.status_check.test("basic")
