# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for running Dev vs Prod Safety Gating checks."""

from __future__ import annotations

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/raw_result",
]


@wrap_run_steps
def RunSteps(api):
    pass


def GenTests(api):
    yield api.test("basic")
