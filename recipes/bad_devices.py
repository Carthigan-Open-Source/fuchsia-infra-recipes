# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Scaffolding recipe for running Bad Devices Anomaly Detection."""

from __future__ import annotations

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/raw_result",
    "recipe_engine/step",
]


@wrap_run_steps
def RunSteps(api):
    api.step.empty("bad_devices scaffold")


def GenTests(api):
    yield api.test("basic")
