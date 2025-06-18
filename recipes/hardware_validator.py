# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "recipe_engine/step",
    "recipe_engine/swarming",
]

# the minimum percentage required to run tasks on devices in the target pool.
MIN_CAPACITY = 0.5


def RunSteps(api):
    dimensions = {
        "device_type": "Intel NUC Kit NUC11TNHv5",
        "pool": "fuchsia.dev.tests",
        "fastboot_enabled": "0",
    }
    bots = api.swarming.list_bots("swarming bots", dimensions)
    idle_bots = [
        bot for bot in bots if "task_id" not in bot._bot_json and not bot.is_dead
    ]
    busy_bots = [bot._bot_json["task_id"] for bot in bots if "task_id" in bot._bot_json]

    # This value represents the percentage of available bots.
    available_capacity = len(idle_bots) / len(bots)

    if available_capacity > MIN_CAPACITY:
        # TODO(Michael Adeniyi) replace the empty step with trigger function to launch a no-op task
        api.step.empty(
            "available cappacity of bots",
            log_text=[
                f" number of bots running tasks: {str(len(busy_bots))}",
                f"total number of bots: {str(len(bots))}",
                f"available capacity: {str(available_capacity)}",
            ],
            log_name="available_capacity",
        )
    api.step.empty(
        "bots currently running tasks",
        log_text=busy_bots,
        log_name="busy_bots",
    )


def GenTests(api):
    yield api.test("basic")
