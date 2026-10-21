# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for leasing an infra device."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.lease_infra_device import InputProperties

from RECIPE_MODULES.fuchsia import raw_result as raw_result_module
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    properties as properties_module,
    step as step_module,
    swarming as swarming_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd: cipd_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    swarming: swarming_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    swarming: swarming_module.TEST_API


PROPERTIES = InputProperties

# Default to 60 minutes
DEFAULT_LEASE_DURATION_MINUTES = 60
MAX_LEASE_DURATION_MINUTES = 60

# Default pool
DEFAULT_POOL = "fuchsia.tests"

# Allowed device types. Only devices that have fuchsia cell host testbeds can be leased.
ALLOWED_DEVICE_TYPES = {"Iris"}

# Matches GCP service account email addresses.
SERVICE_ACCOUNT_RE = re.compile(
    r"^[\w\.-]+@[\w\.-]+\.gserviceaccount\.com$", re.IGNORECASE
)


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    assert props.device_type, "device_type is required."
    assert props.service_account, "service_account is required."

    service_account = props.service_account.strip()
    if not SERVICE_ACCOUNT_RE.match(service_account):
        raise api.step.StepFailure(
            f"Invalid service_account '{props.service_account}': expected a valid "
            "GCP service account email ending in '.gserviceaccount.com'."
        )

    device_type = props.device_type
    if device_type not in ALLOWED_DEVICE_TYPES:
        raise api.step.StepFailure(
            f"Device type {device_type} is not supported. "
            f"Options: {', '.join(sorted(ALLOWED_DEVICE_TYPES))}"
        )

    lease_duration_minutes = (
        props.lease_duration_minutes or DEFAULT_LEASE_DURATION_MINUTES
    )
    if lease_duration_minutes < 0:
        raise api.step.StepFailure("Lease duration must be a positive integer.")
    if lease_duration_minutes > MAX_LEASE_DURATION_MINUTES:
        raise api.step.StepFailure(
            f"Lease duration cannot exceed {MAX_LEASE_DURATION_MINUTES} minutes."
        )

    dimensions = {
        "pool": props.pool or DEFAULT_POOL,
        "host_isolation": "cell",
    }
    if props.target_bot_id:
        dimensions["id"] = props.target_bot_id
    else:
        dimensions["device_type"] = device_type

    request = (
        api.swarming.task_request()
        .with_name("lease_infra_device")
        .with_service_account(service_account)
    )

    ensure_file = api.cipd.EnsureFile()
    ensure_file.add_package(
        "fuchsia/third_party/3pp/platform_tools/adb/linux-amd64",
        "latest",
    )
    ensure_file.add_package("fuchsia/third_party/fastboot/linux-amd64", "latest")
    ensure_file.add_package(
        "fuchsia/third_party/openssh-portable/linux-amd64", "latest"
    )
    ensure_file.add_package(
        "fuchsia_internal/infra/foundation/go/lease_infra_device", "latest"
    )

    # Make the timeout one hour longer than the lease duration.
    # This will stop the swarming task from getting killed immediately after the lease ends.
    # This also gives time for the lease to be properly released (shutdown ssh server and clean_reboot).
    # Also, the buffer can be used to implement lease extensions.
    ONE_HOUR = 60 * 60
    request = request.with_slice(
        0,
        request[0]
        .with_dimensions(**dimensions)
        .with_execution_timeout_secs(lease_duration_minutes * 60 + ONE_HOUR)
        .with_cipd_ensure_file(ensure_file)
        # Swarming kills tasks that have no output for the duration of Swarming's
        # io_timeout_secs. We need to increase the io_timeout_secs to be at least
        # the lease duration to prevent the task from being killed.
        .with_io_timeout_secs(lease_duration_minutes * 60 + ONE_HOUR)
        .with_command(
            [
                "./linux-amd64/lease_infra_device",
                f"-duration={lease_duration_minutes}",
                f"-public_key={props.public_key}",
            ]
        ),
    )

    with api.step.nest("launch/collect"):
        triggered_task = api.swarming.trigger(
            "lease " + device_type, requests=[request]
        )
        collected_task = api.swarming.collect("leased " + device_type, triggered_task)

    with api.step.nest("leases"):
        for task in collected_task:
            leased_device_id = task.bot_id or device_type
            step = api.step.empty(leased_device_id)
            if not task.success:
                if task.state == api.swarming.TaskState.COMPLETED:
                    step.presentation.status = api.step.FAILURE
                    raise api.step.StepFailure(f"Lease failed on {leased_device_id}.")
                step.presentation.status = api.step.INFRA_FAILURE
                raise api.step.InfraFailure(f"Infra failure on {leased_device_id}.")


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic_test")
        + api.properties(
            device_type="Iris",
            service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
        )
    )
    yield (
        api.test("lease_task_failure", status="FAILURE")
        + api.properties(
            device_type="Iris",
            service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
        )
        + api.step_data(
            "launch/collect.leased Iris",
            api.swarming.collect(
                [
                    api.swarming.task_result(
                        id="0",
                        name="lease_infra_device",
                        state=api.swarming.TaskState.COMPLETED,
                        failure=True,
                    )
                ]
            ),
        )
    )
    yield (
        api.test("lease_task_infra_failure", status="INFRA_FAILURE")
        + api.properties(
            device_type="Iris",
            service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
        )
        + api.step_data(
            "launch/collect.leased Iris",
            api.swarming.collect(
                [
                    api.swarming.task_result(
                        id="0",
                        name="lease_infra_device",
                        state=api.swarming.TaskState.NO_RESOURCE,
                        failure=True,
                    )
                ]
            ),
        )
    )
    yield (
        api.test("invalid_service_account", status="FAILURE")
        + api.properties(
            device_type="Iris",
            service_account="user@google.com",
        )
    )
    yield (
        api.test("disallowed_device_type", status="FAILURE")
        + api.properties(
            device_type="unsupported",
            service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
        )
    )

    yield (
        api.test("custom_pool")
        + api.properties(
            device_type="Iris",
            pool="fuchsia.custom.pool",
            service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
        )
    )

    yield (
        api.test("custom_bot_id")
        + api.properties(
            device_type="Iris",
            target_bot_id="fuchsia-iris-bot-001",
            service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
        )
    )

    yield (
        api.test("exceed_max_lease_duration", status="FAILURE")
        + api.properties(
            device_type="Iris",
            lease_duration_minutes=MAX_LEASE_DURATION_MINUTES + 1,
            service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
        )
    )

    yield (
        api.test("negative_lease_duration", status="FAILURE")
        + api.properties(
            device_type="Iris",
            lease_duration_minutes=-1,
            service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
        )
    )
