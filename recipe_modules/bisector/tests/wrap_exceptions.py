# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator

from recipe_engine import post_process, recipe_api, recipe_test_api

_FUCHSIA = "https://fuchsia.googlesource.com/fuchsia"

DEPS = [
    "fuchsia/bisector",
    "recipe_engine/step",
]


def RunSteps(api: recipe_api.RecipeApi):
    raise api.bisector.wrap_exception(api.step.StepFailure("original failure"))


def GenTests(
    api: recipe_test_api.RecipeTestApi,
) -> Iterator[recipe_test_api.TestData]:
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
        api.test("not-in-bisection", status="FAILURE")
        + api.bisector.not_in_bisection()
        + api.post_check(
            post_process.SummaryMarkdownRE,
            r"^original failure$",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("failing-one", status="FAILURE")
        + api.bisector.in_bisection(
            passing_blamelist=["abc"],
            failing_blamelist=["123"],
        )
        + launched_by_bisector()
        + blame_includes("123")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("failing-multiple", status="FAILURE")
        + api.bisector.in_bisection(
            passing_blamelist=["abc", "def"],
            failing_blamelist=["123", "456"],
        )
        + launched_by_bisector()
        + blame_includes("123")
        + blame_includes("456")
        + api.post_process(post_process.DropExpectation)
    )
