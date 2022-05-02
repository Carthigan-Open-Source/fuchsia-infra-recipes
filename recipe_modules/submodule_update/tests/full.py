# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY3"

DEPS = [
    "fuchsia/status_check",
    "fuchsia/submodule_update",
    "recipe_engine/json",
    "recipe_engine/path",
]


def RunSteps(api):
    api.submodule_update.submodule_update(
        "update submodules",
        api.path["start_dir"].join("submodule_inputs.json"),
    )

    api.submodule_update.integration_update(
        "integration update",
        api.path["start_dir"].join("integration_inputs.json"),
        no_commit=True,
    )


def GenTests(api):
    yield (
        api.status_check.test("basic")
        + api.step_data(
            "update submodules",
            api.json.output({}),
        )
        + api.step_data(
            "integration update",
            api.json.output({}),
        )
    )
