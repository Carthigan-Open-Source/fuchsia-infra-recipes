# Copyright 2023 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/toml",
    "recipe_engine/path",
]


def RunSteps(api):
    api.toml.read_file(
        "read test.toml", api.path.cleanup_dir / "test.toml", test_data={}
    )


def GenTests(api):
    yield api.test("basic")
