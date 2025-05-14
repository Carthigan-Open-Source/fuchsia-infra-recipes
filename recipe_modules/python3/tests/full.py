# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/python3",
    "recipe_engine/path",
    "recipe_engine/platform",
]


def RunSteps(api):
    api.python3("run script.py", [api.path.start_dir / "script.py"])


def GenTests(api):
    yield api.test("basic")
    yield api.test("windows") + api.platform.name("win")
