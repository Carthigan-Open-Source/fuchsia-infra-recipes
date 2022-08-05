# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.chromium.org.luci.lucictx import sections as sections_pb2


DEPS = [
    "fuchsia/reported_step",
    "fuchsia/status_check",
    "recipe_engine/context",
    "recipe_engine/step",
]


def RunSteps(api):
    with api.reported_step("a_test_id", "echo", ["echo", "reported_step_test"]) as step:
        step.presentation.logs["test"] = "This is a test log"

    with api.reported_step(
        "test_id",
        "raising step",
        ["echo", "reported failed step"],
        ok_ret="any",
    ) as step:
        if step.retcode:
            step.presentation.status = api.step.FAILURE
            raise api.step.StepFailure("test failing step")


def GenTests(api):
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

    yield (api.status_check.test("basic") + luci_context)

    yield (
        api.status_check.test("raising_step", "failure")
        + luci_context
        + api.step_data("raising step.execute", retcode=1)
    )
