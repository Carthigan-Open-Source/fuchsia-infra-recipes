# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/aemu_downloader",
    "recipe_engine/path",
]


def RunSteps(api):
    api.aemu_downloader.get_latest_build_id(
        "find bid",
    )
    api.aemu_downloader.download(
        "download",
        "12345",
        api.path["tmp_base"],
    )


def GenTests(api):
    yield api.test("basic")
