# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.lucictx import sections as sections_pb2
from PB.go.chromium.org.luci.resultdb.proto.v1.failure_reason import FailureReason
from PB.go.chromium.org.luci.resultdb.proto.v1.test_result import TestResult

from RECIPE_MODULES.fuchsia import reported_step as reported_step_module
from RECIPE_MODULES.recipe_engine import context as context_module, step as step_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    reported_step: reported_step_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    context: context_module.TEST_API


def RunSteps(api: DEPS) -> None:
    step = api.step("echo", ["echo", "reported_step_test"])
    step.presentation.logs["test"] = "This is a test log"
    api.reported_step.upload("echo_test_id", step)

    step = api.step(
        "raising step",
        ["echo", "reported failed step"],
        ok_ret="any",
    )
    try:
        if step.retcode:
            step.presentation.status = api.step.FAILURE
            raise api.step.StepFailure("test failing step")
    finally:
        api.reported_step.upload("raising_step_id", step)

    step = api.step("preparing step", ["echo", "reported_step_test"])
    prepared_step = api.reported_step.prepare_step("prepared_step", step)
    prepared_step.add_log("specific_log")
    prepared_step.add_artifact("string_artifact", "this is the content")
    prepared_step.add_artifact("list_artifact", ["this", "is", "a", "list", "artifact"])
    prepared_step.upload()

    step = api.step("changing test status step", ["echo", "reported_step_test"])
    prepared_step = api.reported_step.prepare_step("changing_test_status", step)
    prepared_step.set_test_status(
        TestResult.Status.FAILED,
        failure_reason=FailureReason(
            kind=FailureReason.Kind.ORDINARY,
            errors=[FailureReason.Error(message="this is a test failure message")],
        ),
    )
    prepared_step.upload()

    step = api.step("truncation step", ["echo", "reported_step_test"])
    prepared_step = api.reported_step.prepare_step("truncation_test", step)
    prepared_step.set_test_status(
        TestResult.Status.FAILED,
        failure_reason=FailureReason(
            kind=FailureReason.Kind.ORDINARY,
            errors=[FailureReason.Error(message="😀a" * 1000)],
        ),
    )
    prepared_step.upload()


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    luci_context = api.context.luci_context(
        realm=sections_pb2.Realm(name="proj:realm"),
        resultdb=sections_pb2.ResultDB(
            current_invocation=sections_pb2.ResultDBInvocation(
                name="invocations/inv",
                update_token="token",
            ),
            hostname="rdbhost",
        ),
    )

    yield api.test("basic") + luci_context

    yield (
        api.test("raising_step", status="FAILURE")
        + luci_context
        + api.step_data("raising step", retcode=1)
    )

    yield api.test("resultdb_not_enabled")
