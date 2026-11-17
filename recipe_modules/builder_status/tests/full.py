# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Full test of builder_status module."""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.builder_status.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    builder_status as builder_status_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    builder_status: builder_status_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    builder_status: builder_status_module.TEST_API
    properties: properties_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
  bool include_incomplete = 1;
  bool include_canceled = 2;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    # Invoking _does_builder_exist directly for coverage.
    this_builder = api.buildbucket.build.builder
    api.builder_status._does_builder_exist(
        project=this_builder.project,
        bucket=this_builder.bucket,
        builder=this_builder.builder,
    )

    builder = api.builder_status.retrieve(
        bucket="ci",
        builder="test",
        n=10,
        include_incomplete=props.include_incomplete,
        include_canceled=props.include_canceled,
        max_age=datetime.timedelta(days=7),
    )
    with api.step.nest("builder") as pres:
        pres.step_summary_text = repr(builder)

    if builder.exists:
        api.step("exists", [])
    else:
        api.step("does not exist", [])

    if builder.incomplete_included:
        if api.builder_status.is_incomplete(builder):
            api.step("is incomplete", [])
    else:
        api.step("skipping incomplete", [])

    if api.builder_status.is_passing(builder):
        api.step("is passing", [])

    if api.builder_status.has_recently_passed(builder):
        api.step("has recently passed", [])

    if api.builder_status.has_recently_passed(builder, n=2):
        api.step("has recently passed 2", [])

    if api.builder_status.has_recently_failed(builder):
        api.step("has recently failed", [])

    if api.builder_status.has_recently_failed(builder, n=2):
        api.step("has recently failed 2", [])

    with api.step.nest("link") as pres:
        pres.links["link"] = builder.link


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def props(
        include_incomplete: bool = True, include_canceled: bool = False
    ) -> recipe_test_api.TestData:
        _ = api.builder_status.canceled()
        return api.properties(
            InputProperties(
                include_incomplete=include_incomplete,
                include_canceled=include_canceled,
            )
        )

    def assert_exists() -> recipe_test_api.TestData:
        return api.post_process(post_process.MustRun, "exists") + api.post_process(
            post_process.DoesNotRun, "does not exist"
        )

    def assert_does_not_exist() -> recipe_test_api.TestData:
        return api.post_process(post_process.DoesNotRun, "exists") + api.post_process(
            post_process.MustRun, "does not exist"
        )

    def assert_skipped_incomplete() -> recipe_test_api.TestData:
        return api.post_process(post_process.MustRun, "skipping incomplete")

    def assert_incomplete() -> recipe_test_api.TestData:
        return api.post_process(post_process.MustRun, "is incomplete")

    def assert_not_incomplete() -> recipe_test_api.TestData:
        return api.post_process(post_process.DoesNotRun, "is incomplete")

    def assert_passing() -> recipe_test_api.TestData:
        return api.post_process(post_process.MustRun, "is passing")

    def assert_not_passing() -> recipe_test_api.TestData:
        return api.post_process(post_process.DoesNotRun, "is passing")

    def assert_recently_passed() -> recipe_test_api.TestData:
        return api.post_process(post_process.MustRun, "has recently passed")

    def assert_recently_passed_2() -> recipe_test_api.TestData:
        return api.post_process(post_process.MustRun, "has recently passed 2")

    def assert_not_recently_passed() -> recipe_test_api.TestData:
        return api.post_process(post_process.DoesNotRun, "has recently passed")

    def assert_not_recently_passed_2() -> recipe_test_api.TestData:
        return api.post_process(post_process.DoesNotRun, "has recently passed 2")

    def assert_recently_failed() -> recipe_test_api.TestData:
        return api.post_process(post_process.MustRun, "has recently failed")

    def assert_recently_failed_2() -> recipe_test_api.TestData:
        return api.post_process(post_process.MustRun, "has recently failed 2")

    def assert_not_recently_failed() -> recipe_test_api.TestData:
        return api.post_process(post_process.DoesNotRun, "has recently failed")

    def assert_not_recently_failed_2() -> recipe_test_api.TestData:
        return api.post_process(post_process.DoesNotRun, "has recently failed 2")

    def assert_link() -> recipe_test_api.TestData:
        return api.post_process(
            post_process.LinkEquals,
            "link",
            "link",
            "https://cr-buildbucket.appspot.com/builder/fuchsia/ci/test",
        )

    def drop_expectations_must_be_last() -> recipe_test_api.TestData:
        # No need for expectation files, everything of note here is tested by
        # assertions. This must be the last thing added to the test.
        return api.post_process(post_process.DropExpectation)

    yield (
        api.buildbucket_util.test("no_buildbucket_config")
        + props()
        + assert_exists()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("bucket_does_not_exist")
        + props()
        + api.builder_status.buildbucket_config(foo=("bar", "baz"))
        + assert_does_not_exist()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("builder_does_not_exist")
        + props()
        + api.builder_status.buildbucket_config(ci=("bar", "baz"))
        + assert_does_not_exist()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("none")
        + props()
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results([])
        + assert_exists()
        + assert_not_incomplete()
        + assert_not_passing()
        + assert_recently_passed()
        + assert_recently_passed_2()
        + assert_not_recently_failed()
        + assert_not_recently_failed_2()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("one_pass")
        + props(include_incomplete=False)
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results([api.builder_status.passed()])
        + assert_exists()
        + assert_skipped_incomplete()
        + assert_passing()
        + assert_recently_passed()
        + assert_recently_passed_2()
        + assert_not_recently_failed()
        + assert_not_recently_failed_2()
        + assert_link()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("one_scheduled_one_incomplete_one_pass")
        + props()
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results(
            [
                api.builder_status.scheduled(),
                api.builder_status.running(),
                api.builder_status.passed(),
            ]
        )
        + assert_exists()
        + assert_incomplete()
        + assert_passing()
        + assert_recently_passed()
        + assert_not_recently_passed_2()
        + assert_not_recently_failed()
        + assert_not_recently_failed_2()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("one_fail")
        + props()
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results([api.builder_status.failure()])
        + assert_exists()
        + assert_not_incomplete()
        + assert_not_passing()
        + assert_not_recently_passed()
        + assert_not_recently_passed_2()
        + assert_recently_failed()
        + assert_recently_failed_2()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("one_scheduled_one_incomplete_one_fail")
        + props()
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results(
            [
                api.builder_status.scheduled(),
                api.builder_status.running(),
                api.builder_status.failure(),
            ]
        )
        + assert_exists()
        + assert_incomplete()
        + assert_not_passing()
        + assert_not_recently_passed()
        + assert_not_recently_passed_2()
        + assert_recently_failed()
        + assert_not_recently_failed_2()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("one_pass_one_fail")
        + props()
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results(
            [api.builder_status.passed(), api.builder_status.failure()]
        )
        + assert_exists()
        + assert_not_incomplete()
        + assert_passing()
        + assert_recently_passed()
        + assert_recently_passed_2()
        + assert_recently_failed()
        + assert_recently_failed_2()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("one_fail_one_pass")
        + props()
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results(
            [api.builder_status.failure(), api.builder_status.passed()]
        )
        + assert_exists()
        + assert_not_incomplete()
        + assert_not_passing()
        + assert_recently_passed()
        + assert_recently_passed_2()
        + assert_recently_failed()
        + assert_recently_failed_2()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("many_passes")
        + props()
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results([api.builder_status.passed()] * 10)
        + assert_exists()
        + assert_not_incomplete()
        + assert_passing()
        + assert_recently_passed()
        + assert_recently_passed_2()
        + assert_not_recently_failed()
        + assert_not_recently_failed_2()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("many_failures")
        + props()
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results([api.builder_status.failure()] * 10)
        + assert_exists()
        + assert_not_incomplete()
        + assert_not_passing()
        + assert_not_recently_passed()
        + assert_not_recently_passed_2()
        + assert_recently_failed()
        + assert_recently_failed_2()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("one_infra")
        + props()
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results([api.builder_status.infra_failure()])
        + assert_exists()
        + assert_not_incomplete()
        + assert_not_passing()
        + assert_not_recently_passed()
        + assert_not_recently_passed_2()
        + assert_recently_failed()
        + assert_recently_failed_2()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("one_canceled_included")
        + props(include_incomplete=True, include_canceled=True)
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results([api.builder_status.canceled()])
        + assert_exists()
        + assert_not_incomplete()
        + assert_not_passing()
        + assert_not_recently_passed()
        + assert_recently_failed()
        + drop_expectations_must_be_last()
    )

    yield (
        api.buildbucket_util.test("one_canceled_excluded")
        + props(include_incomplete=True, include_canceled=False)
        + api.builder_status.buildbucket_config()
        + api.buildbucket.simulated_search_results([api.builder_status.canceled()])
        + assert_exists()
        + assert_not_incomplete()
        + assert_not_passing()
        + assert_recently_passed()
        + assert_not_recently_failed()
        + drop_expectations_must_be_last()
    )
