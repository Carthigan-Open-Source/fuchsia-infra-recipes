# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipes.fuchsia.hardware_validator import InputProperties

DEPS = [
    "fuchsia/builder_state",
    "fuchsia/cas_util",
    "recipe_engine/cipd",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/swarming",
    "recipe_engine/time",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    # state of previous build
    state = api.builder_state.fetch_previous_state()

    dimensions = {
        "device_type": props.device_type,
        "pool": props.pool,
    }
    data = {}
    bots = api.swarming.list_bots("list swarming bots", dimensions)
    idle_bots = [
        bot for bot in bots if "task_id" not in bot._bot_json and not bot.is_dead
    ]

    # This value represents the percentage of available bots.
    available_capacity = len(idle_bots) / len(bots)
    if available_capacity > props.min_capacity:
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
        # collects the results of the triggered tasks
        task = api.swarming.collect("check task", requests)[0]

        temp_dir = api.path.mkdtemp("json_upload")
        json_file_path = temp_dir / "data.json"
        # CAS digest of previous state
        prev_cas_digest = state.get("cas_digest")

        if prev_cas_digest:
            try:
                # read the previous json file from cas.
                api.cas_util.download(prev_cas_digest, temp_dir)
                data = api.file.read_json("read previous bot data", json_file_path)

            except api.step.StepFailure:
                data = {}

        tested_bot_id = task.bot_id
        data[tested_bot_id] = {"memtest_date": str(api.time.utcnow())}

        # Upload data to CAS
        api.file.write_json("write bot data", json_file_path, data, indent=4)
        cas_hash = api.cas_util.upload(json_file_path)

        # TODO(michaeladeniyi) Parse file to find a device that matches the criteria of selection and
        # Launch a task targeting that specific device

        # saving the CAS digest of the current state
        state["cas_digest"] = cas_hash
        api.builder_state.save(state)


def GenTests(api):
    yield (
        api.test("basic")
        + api.properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="0.5",
        )
        + api.builder_state({"cas_digest": "hash"})
        + api.step_data(
            "read previous bot data",
            api.file.read_json({"bot_id": {"memtest_date": "date"}}),
            retcode=1,
        )
    )
