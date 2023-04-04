# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/bundle_fetcher",
    "recipe_engine/path",
]


def RunSteps(api):
    api.bundle_fetcher.download(
        [123, 345], "bucket", api.path["start_dir"].join("out_dir")
    )
    api.bundle_fetcher.product_list(
        [123, 345], "bucket", api.path["start_dir"].join("out_dir")
    )


def GenTests(api):
    yield api.test("basic")
