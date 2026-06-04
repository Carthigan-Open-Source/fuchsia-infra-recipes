# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/bundle_fetcher",
    "recipe_engine/path",
]


def RunSteps(api):
    api.bundle_fetcher.product_list(
        [123, 345],
        "bucket",
        api.path.start_dir / "out_dir",
        product_bundles=["product_bundle1", "product_bundle2"],
    )


def GenTests(api):
    yield api.test("basic")
