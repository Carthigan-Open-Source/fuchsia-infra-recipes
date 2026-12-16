# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from recipe_engine import recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builds_service as builds_service_pb2,
)
from PB.recipe_modules.fuchsia.presubmit_util.options import DownstreamProject, Options


class PresubmitUtilTestApi(recipe_test_api.RecipeTestApi):
    Options = Options
    DownstreamProject = DownstreamProject

    def create_cl(
        self,
        name: str,
        nesting: str | None = None,
        test_data: Mapping[str, Any] | None = None,
    ) -> recipe_test_api.TestData:
        step_prefix = nesting + "." if nesting else ""
        if not test_data:
            test_data = {
                "number": 123456,
                "current_revision": "foo",
                "revisions": {"foo": {"number": 1}},
            }
        return self.step_data(
            f"{step_prefix}trigger presubmits.{name}: create CL",
            self.m.json.output(test_data),
        )

    def wait_for_presubmit(
        self,
        name: str,
        success: bool = True,
        times_out_after: int | None = None,
        nesting: str | None = None,
    ) -> recipe_test_api.TestData:
        step_prefix = nesting + "." if nesting else ""
        return self.step_data(
            f"{step_prefix}collect presubmits.{name}: wait for presubmit",
            self.m.json.output(success),
            times_out_after=times_out_after,
        )

    def trigger_tryjobs(
        self,
        name: str,
        tryjob_msgs: Iterable[build_pb2.Build],
        nesting: str | None = None,
    ) -> recipe_test_api.TestData:
        step_prefix = nesting + "." if nesting else ""
        responses = [{"schedule_build": m} for m in tryjob_msgs]
        return self.m.buildbucket.simulated_schedule_output(
            batch_response=builds_service_pb2.BatchResponse(responses=responses),
            step_name=f"{step_prefix}trigger presubmits.{name}: trigger tryjobs.schedule",
        )

    def collect_tryjobs(
        self,
        name: str,
        tryjob_msgs: Sequence[build_pb2.Build],
        nesting: str | None = None,
    ) -> recipe_test_api.TestData:
        step_prefix = nesting + "." if nesting else ""
        return self.m.buildbucket.simulated_collect_output(
            tryjob_msgs,
            step_name=f"{step_prefix}collect presubmits.{name}: collect tryjobs.collect",
        )
