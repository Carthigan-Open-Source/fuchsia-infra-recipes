# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for running Bad Devices Anomaly Detection."""

from __future__ import annotations

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/raw_result",
    "recipe_engine/step",
]


@wrap_run_steps
def RunSteps(api):
    runner_test_py = api.resource("bad_devices_runner_test.py")
    runner_spec = api.resource("bad_devices_runner.vpython3")

    api.step(
        "Run Bad Devices unit tests",
        [
            "vpython3",
            "-vpython-spec",
            runner_spec,
            runner_test_py,
            "-v",
        ],
    )


def GenTests(api):
    yield api.test("basic")
