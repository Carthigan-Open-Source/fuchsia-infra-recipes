# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from __future__ import annotations

DEPS = [
    "recipe_engine/cipd",
    "recipe_engine/swarming",
]


# The minimum percentage of idle bots required to run tasks on devices in the target pool.
MIN_CAPACITY = 0.5


def RunSteps(api):
    dimensions = {
        "device_type": "Intel NUC Kit NUC11TNHv5",
        "pool": "fuchsia.dev.tests",
    }

    bots = api.swarming.list_bots("list swarming bots", dimensions)
    idle_bots = [
        bot for bot in bots if "task_id" not in bot._bot_json and not bot.is_dead
    ]

    # This value represents the percentage of available bots.
    available_capacity = len(idle_bots) / len(bots)
    if available_capacity > MIN_CAPACITY:
        request = (
            api.swarming.task_request()
            .with_name("hardware validator")
            .with_service_account(
                "hardware-validator-builder@fuchsia-internal-service-accts.iam.gserviceaccount.com"
            )
        )
        ensure_file = api.cipd.EnsureFile()
        ensure_file.add_package(
            "fuchsia_internal/infra/foundation/go/hardware_validator",
            "latest",
        )
        ensure_file.add_package(
            "fuchsia_internal/infra/memtest/mt86",
            "UmOGibMiQqr3oaHEPwKDZFykn-JVmupokV9CSf34NiIC",
            subdir="boot_assets",
        )
        env_vars = {"BOOTSERVER_PATH": ".", "IMAGE_MANIFEST_PATH": "."}
        request = request.with_slice(
            0,
            request[0]
            .with_command(
                [
                    "./linux-amd64/hardware_validator",
                    "--logtostderr",
                    "-boot_assets_path=./boot_assets",
                ]
            )
            .with_env_vars(**env_vars)
            .with_dimensions(**dimensions)
            .with_cipd_ensure_file(ensure_file)
            .with_expiration_secs(3600)
            .with_io_timeout_secs(600),
        )

        requests = api.swarming.trigger("hardware validator", requests=[request])
        api.swarming.collect("check task", requests)


def GenTests(api):
    yield api.test("basic")
