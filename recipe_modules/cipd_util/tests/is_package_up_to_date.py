# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.cipd_util.tests.is_package_up_to_date import (
    InputProperties,
)

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cipd_util as cipd_util_module,
)
from RECIPE_MODULES.recipe_engine import (
    assertions as assertions_module,
    cipd as cipd_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    assertions: assertions_module.API
    cipd_util: cipd_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    properties: properties_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    bool expect_up_to_date = 1;
    string package_name = 2;
    map<string, string> tags = 3;
}
"""

PROPERTIES = InputProperties

_PACKAGE = "fuchsia/test/package/${platform}"


def RunSteps(api: DEPS, props: InputProperties) -> None:
    up_to_date = api.cipd_util.is_package_up_to_date(
        props.package_name,
        props.tags,
    )
    api.assertions.assertEqual(up_to_date, props.expect_up_to_date)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    tag_key = "git_revision"
    tag_value = "abc1234"
    search_tags = {tag_key: tag_value}
    tag = f"{tag_key}:{tag_value}"

    yield (
        api.buildbucket_util.test("existing_package")
        + api.properties(
            InputProperties(
                expect_up_to_date=True,
                package_name=_PACKAGE,
                tags=search_tags,
            )
        )
        + api.step_data(
            f"check package up-to-date.cipd search {_PACKAGE} {tag}",
            api.cipd.example_search(_PACKAGE),
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"check package up-to-date.cipd search {_PACKAGE} {tag}",
            [tag],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("missing_package")
        + api.properties(
            InputProperties(
                expect_up_to_date=False, package_name=_PACKAGE, tags=search_tags
            )
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("tryjob_pure_query", tryjob=True)
        + api.properties(
            InputProperties(
                expect_up_to_date=True, package_name=_PACKAGE, tags=search_tags
            )
        )
        + api.step_data(
            f"check package up-to-date.cipd search {_PACKAGE} {tag}",
            api.cipd.example_search(_PACKAGE),
        )
        + api.post_process(
            post_process.StepCommandContains,
            f"check package up-to-date.cipd search {_PACKAGE} {tag}",
            [tag],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("empty_pkg_name")
        + api.properties(InputProperties(package_name="", tags=search_tags))
        + api.post_process(post_process.DropExpectation)
    )

    tag_key_2, tag_value_2 = "foo", "bar"
    multi_tags = search_tags | {tag_key_2: tag_value_2}
    tag2 = f"{tag_key_2}:{tag_value_2}"
    yield (
        api.buildbucket_util.test("multiple_tags_all_found")
        + api.properties(
            InputProperties(
                expect_up_to_date=True, package_name=_PACKAGE, tags=multi_tags
            )
        )
        + api.step_data(
            f"check package up-to-date.cipd search {_PACKAGE} {tag}",
            api.cipd.example_search(_PACKAGE),
        )
        + api.step_data(
            f"check package up-to-date.cipd search {_PACKAGE} {tag2}",
            api.cipd.example_search(_PACKAGE),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("multiple_tags_missing_second")
        + api.properties(
            InputProperties(
                expect_up_to_date=False, package_name=_PACKAGE, tags=multi_tags
            )
        )
        + api.step_data(
            f"check package up-to-date.cipd search {_PACKAGE} {tag}",
            api.cipd.example_search(_PACKAGE),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("multiple_tags_different_instances")
        + api.properties(
            InputProperties(
                expect_up_to_date=False, package_name=_PACKAGE, tags=multi_tags
            )
        )
        + api.step_data(
            f"check package up-to-date.cipd search {_PACKAGE} {tag}",
            api.cipd.example_search(_PACKAGE, ["instance-id-1"]),
        )
        + api.step_data(
            f"check package up-to-date.cipd search {_PACKAGE} {tag2}",
            api.cipd.example_search(_PACKAGE, ["instance-id-2"]),
        )
        + api.post_process(post_process.DropExpectation)
    )
