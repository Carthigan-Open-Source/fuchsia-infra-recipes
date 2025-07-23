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
            .with_name(props.validation_type + "_validation")
            .with_service_account(
                "hardware-validator-builder@fuchsia-internal-service-accts.iam.gserviceaccount.com"
            )
        )
        ensure_file = api.cipd.EnsureFile()
        ensure_file.add_package(
            "fuchsia_internal/infra/foundation/go/hardware_validator",
            "latest",
        )
        if props.validation_type == "memtest":
            ensure_file.add_package(
                "fuchsia_internal/infra/memtest/mt86",
                "UmOGibMiQqr3oaHEPwKDZFykn-JVmupokV9CSf34NiIC",
                subdir="boot_assets",
            )
        else:
            ensure_file.add_package(
                "fuchsia/third_party/fastboot/linux-amd64",
                "2MY_HAUvXhsn0qufs5S7Sqg6nT06UKO_cRiw7GzjboIC",
            )

        env_vars = {"BOOTSERVER_PATH": ".", "IMAGE_MANIFEST_PATH": "."}
        request = request.with_slice(
            0,
            request[0]
            .with_command(
                [
                    "./linux-amd64/hardware_validator",
                    "--logtostderr",
                    (
                        "-boot_assets_path=./boot_assets"
                        if props.validation_type == "memtest"
                        else "-mode=" + props.validation_type
                    ),
                ]
            )
            .with_env_vars(**env_vars)
            .with_dimensions(**dimensions)
            .with_cipd_ensure_file(ensure_file)
            .with_expiration_secs(3600)
            .with_io_timeout_secs(600),
        )

        with api.step.nest("run"):
            requests = api.swarming.trigger("trigger validation", requests=[request])
            task = api.swarming.collect("collect", requests)[0]
            m = api.step.empty("check state")
            if not task.success:
                if task.state == api.swarming.TaskState.COMPLETED:
                    m.presentation.status = api.step.FAILURE
                    raise api.step.StepFailure("Validation Failure")
                else:
                    m.presentation.status = api.step.INFRA_FAILURE
                    raise api.step.InfraFailure("Infra-Related Failure")

        temp_download_dir = api.path.mkdtemp("hardware_validator_data_download")
        json_file_path = temp_download_dir / "data.json"
        # CAS digest of previous state
        prev_cas_digest = state.get("cas_digest")

        if prev_cas_digest:
            # read the previous Data from cas.
            api.cas_util.download(prev_cas_digest, temp_download_dir)
            data = api.file.read_json("read previous bot data", json_file_path)

        tested_bot_id = task.bot_id
        data[tested_bot_id] = {props.validation_type + "_date": str(api.time.utcnow())}

        for bot in bots:
            bot_id = bot.bot_id
            if bot_id not in data:
                data[bot_id] = {}

        # Upload data to CAS
        api.file.write_json("write bot data", json_file_path, data, indent=4)
        cas_hash = api.cas_util.upload(temp_download_dir)

        # TODO(michaeladeniyi) Parse file to find a device that matches the criteria of selection and
        # Launch a task targeting that specific device

        # saving the CAS digest of the current state
        state["cas_digest"] = cas_hash
        api.builder_state.save(state)


def GenTests(api):
    task_fail = api.swarming.task_result(
        id="0",
        name="memory_validation",
        state=api.swarming.TaskState.COMPLETED,
        failure=True,
        outputs=("test.test"),
        output="Test",
    )
    task_fail_infra = api.swarming.task_result(
        id="0",
        name="memory_validation",
        state=api.swarming.TaskState.NO_RESOURCE,
        failure=True,
        outputs=("test.test"),
        output="Test",
    )
    yield (
        api.test("basic")
        + api.properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="0.5",
            validation_type="memtest",
        )
        + api.builder_state({"cas_digest": "hash"})
        + api.step_data(
            "read previous bot data",
            api.file.read_json({"bot_id": {"memtest_date": "date"}}),
        )
    )
    yield (
        api.test("custom_validation_type")
        + api.properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="0.5",
            validation_type="custom",
        )
        + api.builder_state({"cas_digest": "hash"})
        + api.step_data(
            "read previous bot data",
            api.file.read_json({"bot_id": {"custom_date": "date"}}),
        )
    )

    yield (
        api.test("swarm_task_failure", status="FAILURE")
        + api.properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="0.5",
            validation_type="memtest",
        )
        + api.step_data(
            "run.collect",
            api.swarming.collect([task_fail]),
        )
    )
    yield (
        api.test("swarm_task_failure_infra", status="INFRA_FAILURE")
        + api.properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="0.5",
            validation_type="memtest",
        )
        + api.step_data(
            "run.collect",
            api.swarming.collect([task_fail_infra]),
        )
    )
