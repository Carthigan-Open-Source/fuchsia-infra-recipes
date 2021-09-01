# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/catapult",
    "fuchsia/status_check",
    "recipe_engine/json",
    "recipe_engine/raw_io",
]


def RunSteps(api):
    # Show help.
    api.catapult("help")

    # Upload a histogram set to the Catapult dashboard.
    result = api.catapult.upload(
        input_file=api.json.input({}),
        timeout="30s",
        # Verify kwargs are passed to the generated step
        stdout=api.raw_io.output_text(),
        step_test_data=(lambda: api.raw_io.test_api.stream_output_text("success!")),
    ).stdout
    assert result == "success!"

    # Upload a histogram set without timeout.
    api.catapult.upload(input_file=api.json.input({}))


def GenTests(api):
    yield api.status_check.test("basic")
