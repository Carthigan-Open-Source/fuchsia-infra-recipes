# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.uploader_util.tests.prepare_checkout import (
    InputProperties,
)

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    git as git_module,
    uploader_util as uploader_util_module,
)
from RECIPE_MODULES.recipe_engine import (
    assertions as assertions_module,
    cipd as cipd_module,
    path as path_module,
    platform as platform_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    assertions: assertions_module.API
    path: path_module.API
    uploader_util: uploader_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    git: git_module.TEST_API
    platform: platform_module.TEST_API
    properties: properties_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    int32 min_baking_delay_days = 1;
    bool force_build = 2;
    bool expect_should_build = 3;
    string expect_commit = 4;
    string search_tag_suffix = 5;
    optional bool upload_package = 6;
}
"""

PROPERTIES = InputProperties

_PACKAGE = "fuchsia/test/package/${platform}"


def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout_dir = api.path.start_dir / "src"
    # Default upload_package to True in tests if not explicitly set,
    # to match the default behavior of the API.
    upload_package = props.upload_package if props.HasField("upload_package") else True

    result = api.uploader_util.prepare_checkout(
        pkg_name=_PACKAGE,
        checkout_dir=checkout_dir,
        current_revision="a" * 40,
        search_tag_suffix=props.search_tag_suffix,
        min_baking_delay_days=props.min_baking_delay_days,
        force_build=props.force_build,
        upload_package=upload_package,
    )
    api.assertions.assertEqual(result.should_build, props.expect_should_build)
    expect_commit = props.expect_commit or None
    api.assertions.assertEqual(result.commit, expect_commit)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test("delay_0_days")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(
            InputProperties(
                min_baking_delay_days=0,
                expect_should_build=True,
                expect_commit="a" * 40,
            )
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("build_needed")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(
            InputProperties(
                min_baking_delay_days=14,
                expect_should_build=True,
                expect_commit="b" * 40,
            )
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("up_to_date_skip")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(
            InputProperties(
                min_baking_delay_days=14,
                expect_should_build=False,
                expect_commit="b" * 40,
            )
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.step_data(
            f"prepare uploader checkout.check package up-to-date.cipd search {_PACKAGE} git_revision:{'b' * 40}",
            api.cipd.example_search(_PACKAGE),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("salted_up_to_date_skip")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(
            InputProperties(
                min_baking_delay_days=14,
                search_tag_suffix=",1",
                expect_should_build=False,
                expect_commit="b" * 40,
            )
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.step_data(
            f"prepare uploader checkout.check package up-to-date.cipd search {_PACKAGE} git_revision:{'b' * 40},1",
            api.cipd.example_search(_PACKAGE),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("salted_build_needed")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(
            InputProperties(
                min_baking_delay_days=14,
                search_tag_suffix=",1",
                expect_should_build=True,
                expect_commit="b" * 40,
            )
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("young_repo_skip")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(
            InputProperties(
                min_baking_delay_days=14,
                expect_should_build=False,
                expect_commit="",
            )
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "",
            retcode=128,
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("tryjob_always_build", tryjob=True)
        + api.properties(
            InputProperties(
                min_baking_delay_days=14,
                expect_should_build=True,
                expect_commit="b" * 40,
            )
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("force_build_override")
        + api.properties(
            InputProperties(
                min_baking_delay_days=14,
                force_build=True,
                expect_should_build=True,
                expect_commit="b" * 40,
            )
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "force_build_override_with_upload_package_false_no_check"
        )
        + api.properties(
            InputProperties(
                min_baking_delay_days=14,
                force_build=True,
                upload_package=False,
                expect_should_build=True,
                expect_commit="b" * 40,
            )
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "force_build_false_with_upload_package_false_no_check"
        )
        + api.properties(
            InputProperties(
                min_baking_delay_days=14,
                force_build=False,
                upload_package=False,
                expect_should_build=True,
                expect_commit="b" * 40,
            )
        )
        + api.git.get_baked_commit(
            "prepare uploader checkout.get baked commit",
            "b" * 40,
        )
        + api.post_process(post_process.DropExpectation)
    )
