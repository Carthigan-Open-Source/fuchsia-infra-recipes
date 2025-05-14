# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/catapult",
    "recipe_engine/path",
]


def RunSteps(api):
    api.catapult.upload_test_outputs(api.path.start_dir)


def GenTests(api):
    yield api.test("basic")
