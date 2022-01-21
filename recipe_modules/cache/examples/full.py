# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/cache",
    "fuchsia/status_check",
    "recipe_engine/path",
    "recipe_engine/step",
]


def RunSteps(api):
    with api.cache.guard(cache="example"):
        pass

    try:
        with api.cache.guard(cache="example"):
            api.step.empty("failing step", status=api.step.FAILURE)
    except api.step.StepFailure:
        pass


def GenTests(api):
    yield api.status_check.test("default") + api.path.exists(
        api.path["cache"].join("example", ".GUARD_FILE")
    )
