# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb
from PB.recipe_engine import result as result_pb
from PB.recipe_modules.fuchsia.bisector.tests.summary import InputProperties

from RECIPE_MODULES.fuchsia import bisector as bisector_module
from RECIPE_MODULES.recipe_engine import properties as properties_module

_FUCHSIA = "https://fuchsia.googlesource.com/fuchsia"

INLINE_PROPERTIES_PROTO = """
message InputProperties {
  bool success = 1;
}
"""

PROPERTIES = InputProperties


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    bisector: bisector_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    bisector: bisector_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS, props: InputProperties) -> result_pb.RawResult:
    status = common_pb.SUCCESS if props.success else common_pb.FAILURE

    # Deliberately call api.bisector.summary() twice for coverage.
    return result_pb.RawResult(
        summary_markdown=api.bisector.summary(
            api.bisector.summary(
                "original summary",
                status=status,
            ),
            status=status,
        ),
        status=status,
    )


def GenTests(
    api: TEST_DEPS,
) -> Iterator[recipe_test_api.TestData]:
    def test(
        *args: Any, status: str = "SUCCESS", **kwargs: Any
    ) -> recipe_test_api.TestData:
        return api.test(*args, status=status, **kwargs) + api.properties(
            InputProperties(success=(status == "SUCCESS"))
        )

    def launched_by_bisector() -> recipe_test_api.TestData:
        return api.post_check(
            post_process.SummaryMarkdownRE,
            r"This build was launched by the bisector on an older commit\.",
        )

    def blame_includes(commit: str) -> recipe_test_api.TestData:
        commit *= 40
        commit7 = commit[0:7]
        commit40 = commit[0:40]
        return api.post_check(
            post_process.SummaryMarkdownRE,
            rf"\* \[{commit7}\]\(https://pigweed\.googlesource\.com/"
            rf"pigweed/pigweed/\+/{commit40}\)",
        )

    yield (
        test("not-in-bisection")
        + api.bisector.not_in_bisection()
        + api.post_check(
            post_process.SummaryMarkdownRE,
            r"^original summary$",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("passing-one")
        + api.bisector.in_bisection(
            passing_blamelist=["abc"],
            failing_blamelist=["123"],
        )
        + launched_by_bisector()
        + blame_includes("abc")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("passing-multiple")
        + api.bisector.in_bisection(
            passing_blamelist=["abc", "def"],
            failing_blamelist=["123", "456"],
        )
        + launched_by_bisector()
        + blame_includes("abc")
        + blame_includes("def")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("failing-one", status="FAILURE")
        + api.bisector.in_bisection(
            passing_blamelist=["abc"],
            failing_blamelist=["123"],
        )
        + launched_by_bisector()
        + blame_includes("123")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("failing-multiple", status="FAILURE")
        + api.bisector.in_bisection(
            passing_blamelist=["abc", "def"],
            failing_blamelist=["123", "456"],
        )
        + launched_by_bisector()
        + blame_includes("123")
        + blame_includes("456")
        + api.post_process(post_process.DropExpectation)
    )
