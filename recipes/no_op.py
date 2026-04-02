# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe that does nothing.

Useful for soft-deleting builders but leaving their builder history pages
visible.
"""

from __future__ import annotations

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.no_op import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/raw_result",
    "recipe_engine/properties",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api, props):
    del api
    if props.build_status == common_pb2.STATUS_UNSPECIFIED:
        props.build_status = common_pb2.SUCCESS
    return result_pb2.RawResult(
        summary_markdown=props.summary_markdown, status=props.build_status
    )


def GenTests(api):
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
