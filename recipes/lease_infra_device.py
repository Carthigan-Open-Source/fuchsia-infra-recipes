# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for leasing an infra device."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builder_common as builder_common_pb2,
    builds_service as builds_service_pb2,
    common as common_pb2,
)
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.lease_infra_device import InputProperties

from RECIPE_MODULES.fuchsia import raw_result as raw_result_module
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    properties as properties_module,
    step as step_module,
    swarming as swarming_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    cipd: cipd_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    swarming: swarming_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    properties: properties_module.TEST_API
    swarming: swarming_module.TEST_API


PROPERTIES = InputProperties

# Default to 60 minutes
DEFAULT_LEASE_DURATION_MINUTES = 60
MAX_LEASE_DURATION_MINUTES = 60

# Pool to lease devices from.
LEASE_POOL = "fuchsia.tests.lease"

# Allowed device types. Only devices that have fuchsia cell host testbeds can be leased.
ALLOWED_DEVICE_TYPES = {"Iris"}

# Bucket and builder name of the lease builder, used to count the number of
# concurrent leases held by a single user.
LEASE_BUCKET = "global.manual"
LEASE_BUILDER = "lease-infra-device"

# Maximum number of concurrent lease builds a single user may have running.
MAX_CONCURRENT_LEASES_PER_USER = 5

# Matches GCP service account email addresses.
SERVICE_ACCOUNT_RE = re.compile(
    r"^[\w\.-]+@[\w\.-]+\.gserviceaccount\.com$", re.IGNORECASE
)

# Matches the buildbucket `created_by` identity of a user, e.g.
# "user:ldap@google.com", capturing the part of the email before the "@".
CREATED_BY_RE = re.compile(r"^user:(?P<ldap>[\w.+-]+)@[\w-]+(\.[\w-]+)+$")


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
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

    ldap = triggering_user_ldap(api)
    check_concurrent_leases(api)

    dimensions = {
        "pool": LEASE_POOL,
        "host_isolation": "cell",
    }
    if props.target_bot_id:
        dimensions["id"] = props.target_bot_id
    else:
        dimensions["device_type"] = device_type

    request = (
        api.swarming.task_request()
        .with_name(f"lease_infra_device-{ldap}")
        .with_service_account(service_account)
        .with_tags({"leased_by": [ldap]})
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

    canceled_reason: str | None = None
    with api.step.nest("leases"):
        for task in collected_task:
            leased_device_id = task.bot_id or props.target_bot_id or device_type
            step = api.step.empty(leased_device_id)
            if not task.success:
                if task.state in (
                    api.swarming.TaskState.KILLED,
                    api.swarming.TaskState.CANCELED,
                ):
                    step.presentation.status = "CANCELED"
                    canceled_reason = (
                        f"Lease task on {leased_device_id} was "
                        f"{task.state.name.lower()}."
                    )
                    continue
                if task.state == api.swarming.TaskState.COMPLETED:
                    step.presentation.status = api.step.FAILURE
                    raise api.step.StepFailure(f"Lease failed on {leased_device_id}.")
                if task.state == api.swarming.TaskState.NO_RESOURCE:
                    if props.target_bot_id:
                        step.presentation.status = api.step.FAILURE
                        raise api.step.StepFailure(
                            f"No matching bot found for target_bot_id "
                            f"'{props.target_bot_id}' in pool '{LEASE_POOL}'. "
                            "Verify the full Swarming bot ID and that the bot "
                            "is alive and in the lease pool."
                        )
                    step.presentation.status = api.step.INFRA_FAILURE
                    raise api.step.InfraFailure(
                        f"No available {device_type} bots found in pool "
                        f"'{LEASE_POOL}' (NO_RESOURCE)."
                    )
                if task.state == api.swarming.TaskState.EXPIRED:
                    step.presentation.status = api.step.FAILURE
                    raise api.step.StepFailure(
                        f"Timed out waiting for {leased_device_id} in pool "
                        f"'{LEASE_POOL}' to become available (EXPIRED)."
                    )
                step.presentation.status = api.step.INFRA_FAILURE
                state_desc = task.state.name if task.state else "UNKNOWN"
                raise api.step.InfraFailure(
                    f"Infra failure on {leased_device_id} ({state_desc})."
                )

    if canceled_reason:
        # Buildbucket only preserves a CANCELED output status when CancelTime is
        # set via CancelBuild; otherwise it converts CANCELED to INFRA_FAILURE.
        # Calling cancel_build here is idempotent if the client already called
        # CancelBuild, and prevents a purple INFRA_FAILURE when CancelTask wins
        # the race or a task is canceled directly in Swarming.
        api.buildbucket.cancel_build(
            api.buildbucket.build.id,
            reason=canceled_reason,
            step_name="cancel build",
        )
        return RawResult(
            summary_markdown=canceled_reason,
            status=common_pb2.CANCELED,
        )
    return None


def triggering_user_ldap(api: DEPS) -> str:
    """Returns the LDAP of the user who triggered this build.

    `created_by` is an identity string like "user:ldap@google.com".
    """
    created_by = api.buildbucket.build.created_by
    match = CREATED_BY_RE.match(created_by)
    if not match:
        raise api.step.StepFailure(
            f"Build was triggered by '{created_by}', expected a user identity "
            "of the form 'user:<email>'."
        )
    return match.group("ldap")


def check_concurrent_leases(api: DEPS) -> None:
    """Fails if the triggering user already has too many active leases."""
    build = api.buildbucket.build
    builder = builder_common_pb2.BuilderID(
        project=build.builder.project,
        bucket=LEASE_BUCKET,
        builder=LEASE_BUILDER,
    )
    predicates = [
        builds_service_pb2.BuildPredicate(
            builder=builder,
            created_by=build.created_by,
            status=status,
        )
        for status in (common_pb2.SCHEDULED, common_pb2.STARTED)
    ]
    builds = api.buildbucket.search_with_multiple_predicates(
        predicates,
        step_name="check concurrent leases",
        fields={"id"},
    )
    other_builds = [b for b in builds if b.id != build.id]
    if len(other_builds) >= MAX_CONCURRENT_LEASES_PER_USER:
        raise api.step.StepFailure(
            f"{build.created_by} already has {len(other_builds)} active "
            f"{LEASE_BUCKET}/{LEASE_BUILDER} builds; at most "
            f"{MAX_CONCURRENT_LEASES_PER_USER} concurrent leases are allowed. "
            "Please wait for an existing lease to finish before starting a new one."
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def build(
        api: TEST_DEPS, created_by: str = "user:someone@google.com"
    ) -> recipe_test_api.TestData:
        return api.buildbucket.generic_build(
            bucket=LEASE_BUCKET,
            builder=LEASE_BUILDER,
            created_by=created_by,
        )

    def search_filters_on_user(check, steps, created_by):
        cmd = steps["check concurrent leases"].cmd
        predicates = [
            json.loads(cmd[i + 1]) for i, arg in enumerate(cmd) if arg == "-predicate"
        ]
        check(predicates)
        for predicate in predicates:
            check(predicate["createdBy"] == created_by)
            check(predicate["builder"]["bucket"] == LEASE_BUCKET)
            check(predicate["builder"]["builder"] == LEASE_BUILDER)

    def task_request_has_user(check, steps, ldap):
        cmd = steps["launch/collect.lease Iris"].cmd
        request = json.loads(cmd[cmd.index("-json-input") + 1])["requests"][0]
        check(request["name"] == f"lease_infra_device-{ldap}")
        check(f"leased_by:{ldap}" in request["tags"])

    def cancels_current_build(check, steps, expected_reason):
        req = json.loads(steps["cancel build"].stdin)["requests"][0]["cancelBuild"]
        check(req["id"] == "8945511751514863184")
        check(req["summaryMarkdown"] == expected_reason)

    yield (
        api.test("basic_test")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
        + api.buildbucket.simulated_multi_predicates_search_results(
            # The current build shows up in the results, but shouldn't count
            # towards the limit.
            [build_pb2.Build(id=8945511751514863184)]
            + [build_pb2.Build(id=i) for i in range(1, MAX_CONCURRENT_LEASES_PER_USER)],
            step_name="check concurrent leases",
        )
        + api.post_check(search_filters_on_user, "user:someone@google.com")
        + api.post_check(task_request_has_user, "someone")
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("too_many_concurrent_leases", status="FAILURE")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
        + api.buildbucket.simulated_multi_predicates_search_results(
            [
                build_pb2.Build(id=i)
                for i in range(1, MAX_CONCURRENT_LEASES_PER_USER + 1)
            ],
            step_name="check concurrent leases",
        )
        + api.post_check(post_process.SummaryMarkdownRE, "already has 5 active")
        + api.post_check(post_process.DoesNotRun, "launch/collect")
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("invalid_created_by", status="FAILURE")
        + build(api, created_by="project:fuchsia")
        + api.properties(
            InputProperties(
                device_type="Iris",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
        + api.post_check(post_process.SummaryMarkdownRE, "expected a user identity")
        + api.post_check(post_process.DoesNotRun, "check concurrent leases")
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("lease_task_failure", status="FAILURE")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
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
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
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
        api.test("lease_task_killed", status="CANCELED")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
        + api.step_data(
            "launch/collect.leased Iris",
            api.swarming.collect(
                [
                    api.swarming.task_result(
                        id="0",
                        name="lease_infra_device-someone",
                        state=api.swarming.TaskState.KILLED,
                        bot_id="fuchsia-iris-bot-001",
                    )
                ]
            ),
        )
        + api.post_check(post_process.StepCanceled, "leases.fuchsia-iris-bot-001")
        + api.post_check(
            cancels_current_build,
            "Lease task on fuchsia-iris-bot-001 was killed.",
        )
        + api.post_check(
            post_process.SummaryMarkdownRE,
            "Lease task on fuchsia-iris-bot-001 was killed",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("lease_task_canceled", status="CANCELED")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
        + api.step_data(
            "launch/collect.leased Iris",
            api.swarming.collect(
                [
                    api.swarming.task_result(
                        id="0",
                        name="lease_infra_device-someone",
                        state=api.swarming.TaskState.CANCELED,
                        bot_id="",
                    )
                ]
            ),
        )
        + api.post_check(post_process.StepCanceled, "leases.Iris")
        + api.post_check(
            cancels_current_build,
            "Lease task on Iris was canceled.",
        )
        + api.post_check(
            post_process.SummaryMarkdownRE,
            "Lease task on Iris was canceled",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("lease_task_no_resource_target_bot", status="FAILURE")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                target_bot_id="fuchsia-iris-bot-001",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
        + api.step_data(
            "launch/collect.leased Iris",
            api.swarming.collect(
                [
                    api.swarming.task_result(
                        id="0",
                        name="lease_infra_device-someone",
                        state=api.swarming.TaskState.NO_RESOURCE,
                        bot_id="",
                    )
                ]
            ),
        )
        + api.post_check(post_process.StepFailure, "leases.fuchsia-iris-bot-001")
        + api.post_check(
            post_process.SummaryMarkdownRE,
            "No matching bot found for target_bot_id 'fuchsia-iris-bot-001'",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("lease_task_expired", status="FAILURE")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                target_bot_id="fuchsia-iris-bot-001",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
        + api.step_data(
            "launch/collect.leased Iris",
            api.swarming.collect(
                [
                    api.swarming.task_result(
                        id="0",
                        name="lease_infra_device-someone",
                        state=api.swarming.TaskState.EXPIRED,
                        bot_id="",
                    )
                ]
            ),
        )
        + api.post_check(post_process.StepFailure, "leases.fuchsia-iris-bot-001")
        + api.post_check(
            post_process.SummaryMarkdownRE,
            "Timed out waiting for fuchsia-iris-bot-001 .*EXPIRED",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("lease_task_bot_died", status="INFRA_FAILURE")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
        + api.step_data(
            "launch/collect.leased Iris",
            api.swarming.collect(
                [
                    api.swarming.task_result(
                        id="0",
                        name="lease_infra_device-someone",
                        state=api.swarming.TaskState.BOT_DIED,
                        bot_id="fuchsia-iris-bot-001",
                    )
                ]
            ),
        )
        + api.post_check(post_process.StepException, "leases.fuchsia-iris-bot-001")
        + api.post_check(
            post_process.SummaryMarkdownRE,
            r"Infra failure on fuchsia-iris-bot-001 \(BOT_DIED\)",
        )
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("invalid_service_account", status="FAILURE")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                service_account="user@google.com",
            )
        )
    )
    yield (
        api.test("disallowed_device_type", status="FAILURE")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="unsupported",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
    )

    yield (
        api.test("custom_bot_id")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                target_bot_id="fuchsia-iris-bot-001",
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
    )

    yield (
        api.test("exceed_max_lease_duration", status="FAILURE")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                lease_duration_minutes=MAX_LEASE_DURATION_MINUTES + 1,
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
    )

    yield (
        api.test("negative_lease_duration", status="FAILURE")
        + build(api)
        + api.properties(
            InputProperties(
                device_type="Iris",
                lease_duration_minutes=-1,
                service_account="my-service-account@fuchsia-infra.iam.gserviceaccount.com",
            )
        )
    )
