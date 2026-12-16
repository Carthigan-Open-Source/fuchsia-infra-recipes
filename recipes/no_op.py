# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe that does nothing.

Useful for soft-deleting builders but leaving their builder history pages
visible.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.no_op import InputProperties

from RECIPE_MODULES.fuchsia import raw_result as raw_result_module
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    raw_result: raw_result_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    del api
    if props.build_status == common_pb2.STATUS_UNSPECIFIED:
        props.build_status = common_pb2.SUCCESS
    return result_pb2.RawResult(
        summary_markdown=props.summary_markdown, status=props.build_status
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.properties(InputProperties(summary_markdown="This is a no-op"))
    )

    yield (
        api.test("fail", status="FAILURE")
        + api.properties(
            InputProperties(
                summary_markdown="This is a no-op",
                build_status=common_pb2.FAILURE,
            )
        )
    )
