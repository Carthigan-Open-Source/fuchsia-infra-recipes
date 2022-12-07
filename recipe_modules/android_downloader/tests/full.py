# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/android_downloader",
    "recipe_engine/path",
]


def RunSteps(api):
    api.android_downloader.get_latest_build_id(
        False,
        "find bid",
    )
    api.android_downloader.download(
        False,
        "download",
        "12345",
        api.path["tmp_base"],
    )
    api.android_downloader.get_latest_build_id(
        True,
        "find bid",
    )
    api.android_downloader.download(
        True,
        "download",
        "12345",
        api.path["tmp_base"],
    )


def GenTests(api):
    yield api.test("basic")
