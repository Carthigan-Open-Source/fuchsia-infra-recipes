# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb
from PB.recipe_engine import result as result_pb
from PB.recipe_modules.fuchsia.bisector.tests.raw_result import InputProperties

_FUCHSIA = "https://fuchsia.googlesource.com/fuchsia"

INLINE_PROPERTIES_PROTO = """
message InputProperties {
  bool success = 1;
  bool none = 2;
}
"""

PROPERTIES = InputProperties

DEPS = [
    "fuchsia/bisector",
    "recipe_engine/properties",
]


def RunSteps(api: recipe_api.RecipeApi, props: InputProperties):
    status = common_pb.SUCCESS if props.success else common_pb.FAILURE

    result: result_pb.RawResult | None = None
    if not props.none:
        result = result_pb.RawResult(
            summary_markdown="original summary",
            status=status,
        )

    return api.bisector.raw_result(result)


def GenTests(
    api: recipe_test_api.RecipeTestApi,
) -> Iterator[recipe_test_api.TestData]:
    def test(*args, status: str = "SUCCESS", none: bool = False, **kwargs):
        return api.test(*args, status=status, **kwargs) + api.properties(
            success=(status == "SUCCESS"),
            none=none,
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
        test("none", none=True)
        + api.bisector.in_bisection(
            passing_blamelist=["abc"],
            failing_blamelist=["123"],
        )
        + launched_by_bisector()
        + blame_includes("abc")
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
