# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.release.tests.release_version import InputProperties

from RECIPE_MODULES.fuchsia import release as release_module
from RECIPE_MODULES.fuchsia.release.api import ReleaseVersion
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    release: release_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    // Major number.
    int32 major = 1;

    // Date as YYYYMMDD.
    string date = 2;

    // Release number.
    int32 release = 3;

    // Candidate number.
    int32 candidate = 4;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    del api
    version_a = ReleaseVersion(
        major=props.major,
        date=int(props.date),
        release=props.release,
        candidate=props.candidate,
    )
    version_string = str(version_a)
    version_b = ReleaseVersion.from_string(version_string)
    assert version_a == version_b

    version_a.candidate += 1
    assert version_a > version_b, 'version with larger "candidate" should be greater'

    version_b.release += 1
    assert version_b > version_a, 'version with larger "release" should be greater'

    version_a.date += 1
    assert version_a > version_b, 'version with larger "date" should be greater'

    version_b.major += 1
    assert version_b > version_a, 'version with larger "major" should be greater'


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def test(
        name: str,
        fail: bool = False,
        major: int = 0,
        date: str = "20191019",
        release: int = 0,
        candidate: int = 1,
    ) -> recipe_test_api.TestData:
        res = api.test(name, status="INFRA_FAILURE" if fail else "SUCCESS")
        res += api.properties(
            InputProperties(
                major=major, date=date, release=release, candidate=candidate
            )
        )
        if fail:
            res += api.expect_exception("AssertionError")
        # Use DropExpectation to avoid generating expectation files, since the
        # expectation files for this recipe would contain only stack traces.
        # Stack traces are brittle because they include recipe file line
        # numbers, and they're not very helpful to include in expectation files.
        res += api.post_process(post_process.DropExpectation)
        return res

    yield test("pass")
    yield test("negative_major", fail=True, major=-1)
    yield test("short_date", fail=True, date="2019")
    yield test("long_date", fail=True, date="2020191019209")
    yield test("negative_release", fail=True, release=-1)
    yield test("zero_candidate", fail=True, candidate=0)
    yield test("negative_candidate", fail=True, candidate=-1)
