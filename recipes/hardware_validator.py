# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections import deque
from collections.abc import Container, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from google.protobuf import json_format

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.hardware_validator import InputProperties

from RECIPE_MODULES.fuchsia import (
    builder_state as builder_state_module,
    cas_util as cas_util_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
    swarming as swarming_module,
    time as time_module,
)
from RECIPE_MODULES.recipe_engine.swarming import api as swarming_api


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    builder_state: builder_state_module.API
    cas_util: cas_util_module.API
    cipd: cipd_module.API
    file: file_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    swarming: swarming_module.API
    time: time_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    builder_state: builder_state_module.TEST_API
    file: file_module.TEST_API
    properties: properties_module.TEST_API
    swarming: swarming_module.TEST_API
    time: time_module.TEST_API


PROPERTIES = InputProperties

DATE_TIME_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    dimensions = {
        "device_type": props.device_type,
        "pool": props.pool,
    }
    bots = api.swarming.list_bots("list swarming bots", dimensions)
    idle_bot_ids = [
        bot.bot_id
        for bot in bots
        if "quarantined" not in bot._bot_json
        and "task_id" not in bot._bot_json
        and "is_dead" not in bot._bot_json
    ]
    bot_ids = [bot.bot_id for bot in bots]
    # state of previous build
    state = api.builder_state.fetch_previous_state()

    # This value represents the percentage of available bots.
    available_capacity = len(idle_bot_ids) / len(bots)

    #  Do not run if there is insufficient available capacity
    if available_capacity <= props.min_capacity:
        prev_cas_digest = state.get("cas_digest")
        if prev_cas_digest:
            temp_download_dir = api.path.mkdtemp("hardware_validator_data_download")
            json_file_path = temp_download_dir / "data.json"
            api.cas_util.download(prev_cas_digest, temp_download_dir)
            data = api.file.read_json("read previous bot data", json_file_path)

            # Upload data to CAS
            api.file.write_json("write bot data", json_file_path, data, indent=4)
            cas_hash = api.cas_util.upload(temp_download_dir)

            # saving the CAS digest of the current state
            state["cas_digest"] = cas_hash
            api.builder_state.save(state)
            return

    request = (
        api.swarming.task_request()
        .with_name(props.validation_type + "_validation")
        .with_service_account(props.service_account)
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
    tested_bot_id = None
    tested_bots = []
    triggered_tasks = []
    bots_to_test_on = []
    sorted_data = {}
    failed_validations = []
    failed_infra = []

    temp_download_dir = api.path.mkdtemp("hardware_validator_data_download")
    json_file_path = temp_download_dir / "data.json"
    # CAS digest of previous state
    prev_cas_digest = state.get("cas_digest")
    current_time = str(api.time.utcnow())

    if prev_cas_digest:
        bots_to_test_on, sorted_data = trigger_tasks_with_previous_state(
            api,
            prev_cas_digest,
            temp_download_dir,
            json_file_path,
            props,
            bot_ids,
            idle_bot_ids,
            current_time,
        )
        for bot in bots_to_test_on:
            task_id = trigger_task(
                api,
                request,
                ensure_file,
                props,
                env_vars,
                dimension={"id": bot, **dimensions},
            )
            triggered_tasks.append(task_id)

    else:
        task_id = trigger_task(api, request, ensure_file, props, env_vars, dimensions)
        triggered_tasks.append(task_id)

    if len(triggered_tasks) == 0:
        prev_cas_digest = state.get("cas_digest")
        if prev_cas_digest:
            temp_download_dir = api.path.mkdtemp("hardware_validator_data_download")
            json_file_path = temp_download_dir / "data.json"
            api.cas_util.download(prev_cas_digest, temp_download_dir)
            data = api.file.read_json("read previous bot data", json_file_path)

            # Upload data to CAS
            api.file.write_json("write bot data", json_file_path, data, indent=4)
            cas_hash = api.cas_util.upload(temp_download_dir)

            # saving the CAS digest of the current state
            state["cas_digest"] = cas_hash
            api.builder_state.save(state)
            return

    collected_tasks = api.swarming.collect("collect triggered tasks", triggered_tasks)

    # Raise step failure for tasks that did not succeed
    for task in collected_tasks:
        tested_bot_id = task.bot_id
        tested_bots.append(tested_bot_id)
        status = ""
        if tested_bot_id is not None:
            status = tested_bot_id
        step = api.step.empty("check " + status)
        if not task.success:
            if task.state == api.swarming.TaskState.COMPLETED:
                failed_validations.append(tested_bot_id)
                step.presentation.status = api.step.FAILURE
            else:
                failed_infra.append(tested_bot_id)
                step.presentation.status = api.step.INFRA_FAILURE

    for bot in tested_bots:
        sorted_data[bot] = {
            props.validation_type + "_date": str(api.time.utcnow()),
            "last_seen": current_time,
        }

    # Upload data to CAS
    api.file.write_json("write bot data", json_file_path, sorted_data, indent=4)
    cas_hash = api.cas_util.upload(temp_download_dir)

    # saving the CAS digest of the current state
    state["cas_digest"] = cas_hash
    api.builder_state.save(state)

    if failed_validations:
        error_string = "Validation Failed on: "
        for bot in failed_validations:
            error_string = error_string + " " + bot
        raise api.step.StepFailure(error_string)

    if failed_infra:
        error_string = "Infra Failure on: "
        for bot in failed_infra:
            error_string = error_string + " " + bot
        raise api.step.InfraFailure(error_string)


def sort_data(
    data: Mapping[str, dict[str, Any]], props: InputProperties
) -> dict[str, dict[str, Any]]:
    """sort data to give priority to bots that do not have not had a memtest run on them."""

    no_memtest_date = deque()
    has_memtest_date = deque()

    for bot, info in data.items():
        if props.validation_type + "_date" not in info:
            no_memtest_date.append((bot, info))
        else:
            has_memtest_date.append((bot, info))
    sorted_items = list(no_memtest_date) + list(has_memtest_date)
    sorted_dict = dict(sorted_items)

    return sorted_dict


def update_last_seen(
    current_time: str, data: dict[str, dict[str, Any]], bots: Sequence[str]
) -> None:
    """Update the last seen fields of the bots in the file and add files from swarming that were not in the file previously."""

    for bot in data:
        if bot in bots:
            data[bot]["last_seen"] = current_time
    for bot in bots:
        if bot not in data:
            data[bot] = {"last_seen": current_time}


def remove_bot(
    api: DEPS, data: dict[str, dict[str, Any]], props: InputProperties
) -> None:
    """function to remove bots that have been in the file in cas beyond the threshold time"""

    for bot in data.copy():
        current_epoch_time = api.time.time()
        last_seen = data[bot].get("last_seen")
        if not last_seen:
            continue
        last_seen__date = datetime.strptime(last_seen, DATE_TIME_FORMAT)
        last_seen_epoch_seconds = last_seen__date.timestamp()
        if current_epoch_time - last_seen_epoch_seconds >= props.old_bot_ttl.seconds:
            del data[bot]


def get_requests(
    request: swarming_api.TaskRequest,
    ensure_file: cipd_module.API.EnsureFile,
    props: InputProperties,
    env_vars: Mapping[str, str],
    dimension: Mapping[str, str],
) -> swarming_api.TaskRequest:
    """function to get the request for a new task"""

    get_request = request.with_slice(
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
        .with_dimensions(**dimension)
        .with_cipd_ensure_file(ensure_file)
        .with_expiration_secs(3600)
        .with_io_timeout_secs(600),
    )
    return get_request


def trigger_task(
    api: DEPS,
    request: swarming_api.TaskRequest,
    ensure_file: cipd_module.API.EnsureFile,
    props: InputProperties,
    env_vars: Mapping[str, str],
    dimension: Mapping[str, str],
) -> str:
    """function to trigger a new task"""

    requests = get_requests(
        request, ensure_file, props, env_vars=env_vars, dimension=dimension
    )
    task = None
    if "id" in dimension:
        task = api.swarming.trigger(f"validate {dimension['id']}", requests=[requests])[
            0
        ]
    else:
        task = api.swarming.trigger("trigger validation", requests=[requests])[0]
    return task.id


def trigger_tasks_with_previous_state(
    api: DEPS,
    prev_cas_digest: str,
    temp_download_dir: config_types.Path,
    json_file_path: config_types.Path,
    props: InputProperties,
    bot_ids: Sequence[str],
    idle_bot_ids: Container[str],
    current_time: str,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """function to launch task on specific bots that match criteria for selection, using the previous build state"""

    bots_to_test_on = []
    # read the previous Data from cas.
    api.cas_util.download(prev_cas_digest, temp_download_dir)
    data = api.file.read_json("read previous bot data", json_file_path)
    remove_bot(api, data, props)
    update_last_seen(current_time, data, bot_ids)
    sorted_data = sort_data(data, props)

    # the maximum number of bots for tasks to be launched on
    count = 0
    for bot in sorted_data:
        if bot in idle_bot_ids:
            current_epoch_time = api.time.time()
            memtest_date = sorted_data[bot].get(props.validation_type + "_date")
            if not memtest_date:
                bots_to_test_on.append(bot)
            else:
                # calculate if bot has been tested or not within the past seven days
                mem_test_date = datetime.strptime(memtest_date, DATE_TIME_FORMAT)
                mem_test_epoch_seconds = mem_test_date.timestamp()
                if (
                    current_epoch_time - mem_test_epoch_seconds
                    >= props.test_interval.seconds
                ):
                    bots_to_test_on.append(bot)

            count += 1
        if count == props.max_bot_count:
            break

    return bots_to_test_on, sorted_data


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        return api.properties(json_format.ParseDict(kwargs, InputProperties()))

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
        api.test("no_available_capacity")
        + properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="2.5",
            validation_type="memtest",
            max_bot_count=3,
            old_bot_ttl="2629743s",
            test_interval="604800s",
            service_account="hardware-validator-builder@fuchsia-internal-service-accts.iam.gserviceaccount.com",
        )
    )
    yield (
        api.test("basic")
        + properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="0.3",
            validation_type="memtest",
            max_bot_count=1,
            old_bot_ttl="2629743s",
            test_interval="604800s",
            service_account="hardware-validator-builder@fuchsia-internal-service-accts.iam.gserviceaccount.com",
        )
        + api.builder_state(
            {"cas_digest": "hash"},
            {},
        )
        + api.time.step(8090000000)
        + api.step_data(
            "read previous bot data",
            api.file.read_json(
                {
                    "build11-dead--device1": {
                        "memtest_date": "2025-04-10 03:15:29.925921",
                        "last_seen": "2025-04-23 03:44:57.386884",
                    },
                    "build12-quarantined--device1": {
                        "memtest_date": "2025-04-10 03:15:29.925921",
                        "last_seen": "2025-04-23 03:44:57.386884",
                    },
                    "build13-maintenance--device1": {
                        "memtest_date": "2025-04-10 03:15:29.925921",
                        "last_seen": "2025-04-23 03:44:57.386884",
                    },
                    "build14-alive--device1": {
                        "memtest_date": "2025-06-10 03:15:29.925921",
                        "last_seen": "2025-06-23 03:44:57.386884",
                    },
                    "bot5": {
                        "memtest_date": "2025-06-10 03:15:29.925921",
                        "last_seen": "2025-07-23 03:44:57.386884",
                    },
                }
            ),
        )
    )
    yield (
        api.test("no_capacity")
        + properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="1",
            validation_type="memtest",
            max_bot_count=1,
            old_bot_ttl="2629743s",
            test_interval="604800s",
            service_account="hardware-validator-builder@fuchsia-internal-service-accts.iam.gserviceaccount.com",
        )
        + api.builder_state(
            {"cas_digest": "hash"},
            {},
        )
        + api.time.step(8090000000)
        + api.step_data(
            "read previous bot data",
            api.file.read_json(
                {
                    "fuchsia-greenhouse-2-2-01--fuchsia-4821-0b31-e2fd": {},
                    "build11-dead--device1": {
                        "memtest_date": "2025-04-10 03:15:29.925921",
                        "last_seen": "2025-04-23 03:44:57.386884",
                    },
                    "build12-quarantined--device1": {
                        "memtest_date": "2025-04-10 03:15:29.925921",
                        "last_seen": "2025-04-23 03:44:57.386884",
                    },
                    "build13-maintenance--device1": {
                        "memtest_date": "2025-04-10 03:15:29.925921",
                        "last_seen": "2025-04-23 03:44:57.386884",
                    },
                    "bot3": {
                        "memtest_date": "2025-06-10 03:15:29.925921",
                        "last_seen": "2025-07-23 03:44:57.386884",
                    },
                    "build14-alive--device1": {
                        "memtest_date": "2025-06-10 03:15:29.925921",
                        "last_seen": "2025-06-23 03:44:57.386884",
                    },
                    "bot5": {
                        "memtest_date": "2025-06-10 03:15:29.925921",
                        "last_seen": "2025-07-23 03:44:57.386884",
                    },
                }
            ),
        )
    )
    yield (
        api.test("no_triggered")
        + properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="0",
            validation_type="memtest",
            max_bot_count=1,
            old_bot_ttl="2629743s",
            test_interval="604800s",
            service_account="hardware-validator-builder@fuchsia-internal-service-accts.iam.gserviceaccount.com",
        )
        + api.builder_state(
            {"cas_digest": "hash"},
            {},
        )
        + api.time.seed(1754489298)
        + api.step_data(
            "read previous bot data",
            api.file.read_json(
                {
                    "fuchsia-greenhouse-2-2-01--fuchsia-4821-0b31-e2fd": {},
                    "build11-dead--device1": {
                        "memtest_date": "2025-04-10 03:15:29.925921",
                        "last_seen": "2025-04-23 03:44:57.386884",
                    },
                    "build12-quarantined--device1": {
                        "memtest_date": "2025-04-10 03:15:29.925921",
                        "last_seen": "2025-04-23 03:44:57.386884",
                    },
                    "build13-maintenance--device1": {
                        "memtest_date": "2025-08-05 03:15:29.925921",
                        "last_seen": "2025-08-05 03:44:57.386884",
                    },
                    "bot3": {
                        "memtest_date": "2025-06-10 03:15:29.925921",
                        "last_seen": "2025-07-23 03:44:57.386884",
                    },
                    "build14-alive--device1": {
                        "memtest_date": "2025-08-05 03:15:29.925921",
                        "last_seen": "2025-08-05 03:44:57.386884",
                    },
                    "bot5": {
                        "memtest_date": "2025-06-10 03:15:29.925921",
                        "last_seen": "2025-07-23 03:44:57.386884",
                    },
                }
            ),
        )
    )
    yield (
        api.test("custom_validation_type")
        + properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="0.3",
            validation_type="custom",
            max_bot_count=3,
            old_bot_ttl="2629743s",
            test_interval="604800s",
            service_account="hardware-validator-builder@fuchsia-internal-service-accts.iam.gserviceaccount.com",
        )
        + api.builder_state(
            {"cas_digest": "hash"},
            {},
        )
        + api.time.step(8090000000)
        + api.step_data(
            "read previous bot data",
            api.file.read_json(
                {
                    "fuchsia-greenhouse-2-2-01--fuchsia-4821-0b31-e2fd": {},
                    "build11-dead--device1": {
                        "custom_date": "2025-06-10 03:15:29.925921"
                    },
                    "build12-quarantined--device1": {
                        "custom_date": "2025-04-10 03:15:29.925921",
                    },
                    "build13-maintenance--device1": {
                        "custom_date": "2025-04-10 03:15:29.925921",
                    },
                    "bot3": {"custom_date": "2025-06-10 03:15:29.925921"},
                    "build14-alive--device1": {
                        "custom_date": "2025-06-10 03:15:29.925921"
                    },
                    "bot5": {"custom_date": "2025-06-10 03:15:29.925921"},
                }
            ),
        )
    )
    yield (
        api.test("swarm_task_failure", status="FAILURE")
        + properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="0.3",
            validation_type="memtest",
            max_bot_count=3,
            old_bot_ttl="2629743s",
            test_interval="604800s",
            component_id="123456",
            service_account="hardware-validator-builder@fuchsia-internal-service-accts.iam.gserviceaccount.com",
        )
        + api.step_data(
            "collect triggered tasks",
            api.swarming.collect([task_fail]),
        )
    )
    yield (
        api.test("swarm_task_failure_infra", status="INFRA_FAILURE")
        + properties(
            device_type="Intel NUC Kit NUC11TNHv5",
            pool="fuchsia.dev.tests",
            min_capacity="0.3",
            validation_type="memtest",
            max_bot_count=3,
            old_bot_ttl="2629743s",
            test_interval="604800s",
            service_account="hardware-validator-builder@fuchsia-internal-service-accts.iam.gserviceaccount.com",
        )
        + api.step_data(
            "collect triggered tasks",
            api.swarming.collect([task_fail_infra]),
        )
    )
