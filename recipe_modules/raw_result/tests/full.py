# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Full test of raw_result module."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb
from PB.recipe_engine import result as result_pb
from PB.recipe_modules.fuchsia.raw_result.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import raw_result as raw_result_module
from RECIPE_MODULES.fuchsia.raw_result import api as raw_result_api
from RECIPE_MODULES.recipe_engine import (
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
  string result = 1;

  bool bisector = 2;
}
"""

PROPERTIES = InputProperties


@raw_result_api.wrap_run_steps
def RunSteps(
    api: DEPS,
    props: InputProperties,
) -> result_pb.RawResult | None:
    if props.result == "step_failure":
        raise api.step.StepFailure(props.result)

    if props.result == "infra_failure":
        raise api.step.InfraFailure(props.result)

    if props.result == "exception":
        raise Exception(props.result)

    if props.result == "raw_success":
        return result_pb.RawResult(
            summary_markdown=props.result,
            status=common_pb.SUCCESS,
        )

    if props.result == "raw_failure":
        return result_pb.RawResult(
            summary_markdown=props.result,
            status=common_pb.FAILURE,
        )

    if props.result == "luci_cv_no_longer_needs_this_tryjob":
        raise api.step.StepFailure("LUCI CV no longer needs this Tryjob")

    if props.result == "none":
        return None

    api.step.empty("should never get here")  # pragma: no cover


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def test(name: str, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        bisector = False
        result = name
        if "_bisector" in name:
            bisector = True
            result = name.replace("_bisector", "")
        return (
            api.test(name, *args, **kwargs)
            + api.properties(
                InputProperties(result=result),
                **{"$fuchsia/bisector": {"enabled": bisector}},
            )
            + api.post_process(post_process.DoesNotRun, "should never get here")
            + api.post_process(post_process.DropExpectation)
        )

    yield test("step_failure", status="FAILURE")
    yield test("infra_failure", status="INFRA_FAILURE")
    yield test("exception") + api.expect_exception("Exception")
    yield test("raw_success", status="SUCCESS")
    yield test("raw_failure", status="FAILURE")
    yield test("luci_cv_no_longer_needs_this_tryjob", status="FAILURE")
    yield test("none", status="SUCCESS")

    yield test("step_failure_bisector", status="FAILURE")
    yield test("infra_failure_bisector", status="INFRA_FAILURE")
    yield test("exception_bisector", status="INFRA_FAILURE")
    yield test("raw_success_bisector", status="SUCCESS")
    yield test("raw_failure_bisector", status="FAILURE")
    yield test("luci_cv_no_longer_needs_this_tryjob_bisector", status="CANCELED")
    yield test("none_bisector", status="SUCCESS")
