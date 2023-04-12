# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/android_downloader",
    "recipe_engine/path",
]


def RunSteps(api):
    api.android_downloader.get_latest_build_id(
        step_name="find bid",
        branch="branch-name",
        artifacts={"target": ["path/to/file"]},
    )
    api.android_downloader.download(
        step_name="download",
        android_build_id="12345",
        artifacts={"target": ["path/to/file"]},
        branch="branch-name",
        output_root=api.path["tmp_base"],
    )


def GenTests(api):
    yield api.test("basic")
