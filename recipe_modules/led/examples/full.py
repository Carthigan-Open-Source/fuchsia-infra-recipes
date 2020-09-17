# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.recipe_modules.recipe_engine.led.properties import (
    InputProperties as LedInputProperties,
)

DEPS = [
    "fuchsia/led",
    "fuchsia/status_check",
    "recipe_engine/properties",
]


def RunSteps(api):
    # Ensures latest version if runtime.is_experimental = true, else pinned
    # version.
    result = api.led("get-swarm")
    # Second call does not call cipd.ensure again.
    result.then("edit")


def GenTests(api):
    yield api.status_check.test("basic") + api.properties(
        **{
            "$recipe_engine/led": LedInputProperties(
                led_run_id="led/user_example.com/abc123",
                isolated_input=LedInputProperties.IsolatedInput(
                    hash="abc123",
                    namespace="default-gzip",
                    server="isolateserver.appspot.com",
                ),
            ),
        }
    )
    yield api.status_check.test("with_cipd_input") + api.properties(
        **{
            "$recipe_engine/led": LedInputProperties(
                led_run_id="led/user_example.com/abc123",
                cipd_input=LedInputProperties.CIPDInput(
                    package="recipe_dir/recipes", version="refs/heads/master",
                ),
            ),
        }
    )
