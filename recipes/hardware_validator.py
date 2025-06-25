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
    busy_bots = [bot for bot in bots if "task_id" in bot._bot_json]

    # This value represents the percentage of available bots.
    available_capacity = len(idle_bots) / len(bots)

    if available_capacity > MIN_CAPACITY:
        request = (
            api.swarming.task_request()
            .with_name("trigerring no-op task")
            .with_service_account(
                "hardware-validator-builder@fuchsia-internal-service-accts.iam.gserviceaccount.com"
            )
        )

        request = request.with_slice(
            0,
            request[0]
            .with_command(["echo", "Helloworld"])
            .with_dimensions(**dimensions)
            .with_expiration_secs(3600)
            .with_io_timeout_secs(600),
        )

        api.swarming.trigger("hello world", requests=[request])

    api.step.empty(
        "bots currently running tasks",
        log_text=busy_bots,
        log_name="busy_bots",
    )


def GenTests(api):
    yield api.test("basic")
