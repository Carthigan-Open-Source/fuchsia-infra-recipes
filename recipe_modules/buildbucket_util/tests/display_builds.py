# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2

from RECIPE_MODULES.fuchsia import buildbucket_util as buildbucket_util_module
from RECIPE_MODULES.recipe_engine import buildbucket as buildbucket_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API


def RunSteps(api: DEPS) -> None:
    builds = api.buildbucket.collect_builds(
        build_ids=[
            123456789012345678,
            987654321098765432,
            112233445566778899,
            199887766554433221,
        ]
    ).values()
    api.buildbucket_util.display_builds("display builds", builds, raise_on_failure=True)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def build(summary_markdown: str | None = None, **kwargs: Any) -> build_pb2.Build:
        b = api.buildbucket.ci_build_message(**kwargs)
        if summary_markdown:
            b.summary_markdown = summary_markdown
        return b

    yield (
        api.test("mixed_with_infra_failures", status="INFRA_FAILURE")
        # Exercise all status colors.
        # Purple failures prioritized over red failures.
        + api.buildbucket.simulated_collect_output(
            [
                build(build_id=123456789012345678, status="SUCCESS"),
                build(
                    build_id=987654321098765432,
                    status="INFRA_FAILURE",
                    summary_markdown="something failed",
                ),
                build(
                    build_id=112233445566778899,
                    status="FAILURE",
                    summary_markdown="something failed",
                ),
                build(build_id=199887766554433221, status="SCHEDULED"),
            ]
        )
    )

    yield (
        api.test("mixed_without_infra_failures", status="FAILURE")
        # With just red failures, raise red.
        + api.buildbucket.simulated_collect_output(
            [
                build(build_id=123456789012345678, status="SUCCESS"),
                build(build_id=987654321098765432, status="FAILURE"),
                build(build_id=112233445566778899, status="FAILURE"),
                build(build_id=199887766554433221, status="SCHEDULED"),
            ]
        )
    )

    yield (
        api.test("failure_summary_truncation", status="FAILURE")
        + api.buildbucket.simulated_collect_output(
            [
                build(
                    build_id=bid,
                    status="FAILURE",
                    summary_markdown="something failed",
                )
                for bid in range(100000000000000000, 100000000000000075)
            ]
        )
    )

    yield (
        api.test("all_passed")
        + api.buildbucket.simulated_collect_output(
            [build(build_id=123456789012345678, status="SUCCESS")]
        )
    )
