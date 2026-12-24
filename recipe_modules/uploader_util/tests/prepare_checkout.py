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
    uploader_util as uploader_util_module,
)
from RECIPE_MODULES.recipe_engine import (
    assertions as assertions_module,
    cipd as cipd_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    assertions: assertions_module.API
    uploader_util: uploader_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    properties: properties_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    repeated string expect_revisions = 1;
    string expect_revision = 2;
}
"""

PROPERTIES = InputProperties

_PACKAGE = "fuchsia/test/package/${platform}"


def RunSteps(api: DEPS, props: InputProperties) -> None:
    revs = api.uploader_util.get_published_git_revisions(_PACKAGE)
    api.assertions.assertEqual(revs, list(props.expect_revisions))
    rev = api.uploader_util.get_published_git_revision(_PACKAGE)
    api.assertions.assertEqual(rev, props.expect_revision or None)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test("single_revision")
        + api.properties(
            InputProperties(
                expect_revisions=["a" * 40],
                expect_revision="a" * 40,
            )
        )
        + api.step_data(
            f"cipd describe {_PACKAGE}",
            api.cipd.example_describe(
                _PACKAGE,
                version="latest",
                test_data_tags=["git_revision:" + "a" * 40],
            ),
        )
        + api.step_data(
            f"cipd describe {_PACKAGE} (2)",
            api.cipd.example_describe(
                _PACKAGE,
                version="latest",
                test_data_tags=["git_revision:" + "a" * 40],
            ),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("multi_revisions")
        + api.properties(
            InputProperties(
                expect_revisions=["a" * 40, "b" * 40],
                expect_revision="a" * 40,
            )
        )
        + api.step_data(
            f"cipd describe {_PACKAGE}",
            api.cipd.example_describe(
                _PACKAGE,
                version="latest",
                test_data_tags=[
                    "git_revision:" + "a" * 40,
                    "git_revisions:" + ",".join(["a" * 40, "b" * 40]),
                ],
            ),
        )
        + api.step_data(
            f"cipd describe {_PACKAGE} (2)",
            api.cipd.example_describe(
                _PACKAGE,
                version="latest",
                test_data_tags=[
                    "git_revision:" + "a" * 40,
                    "git_revisions:" + ",".join(["a" * 40, "b" * 40]),
                ],
            ),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("not_found")
        + api.properties(InputProperties())
        + api.step_data(f"cipd describe {_PACKAGE}", retcode=1)
        + api.step_data(f"cipd describe {_PACKAGE} (2)", retcode=1)
        + api.post_process(post_process.DropExpectation)
    )
