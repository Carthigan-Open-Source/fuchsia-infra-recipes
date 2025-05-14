# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/make",
    "recipe_engine/path",
]


def RunSteps(api):
    api.make(
        step_name="run make",
        build_dir=api.path.start_dir / "out",
        args=["-j8"],
    )


def GenTests(api):
    yield api.test("basic")

    yield api.test("fail", status="FAILURE") + api.step_data("run make", retcode=1)
