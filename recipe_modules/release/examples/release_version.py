# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from RECIPE_MODULES.fuchsia.release.api import ReleaseVersion
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/status_check",
    "recipe_engine/properties",
]

PROPERTIES = {
    "major": Property(kind=int, help="Major number."),
    "date": Property(kind=str, help="Date as YYYYMMDD."),
    "release": Property(kind=int, help="Release number."),
    "candidate": Property(kind=int, help="Candidate number."),
}


def RunSteps(api, major, date, release, candidate):
    version_a = ReleaseVersion(
        major=major, date=date, release=release, candidate=candidate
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


def GenTests(api):
    yield (
        api.status_check.test("pass")
        + api.properties(major=0, date="20191019", release=0, candidate=1)
    )
    yield (
        api.status_check.test("negative_major", status="infra_failure")
        + api.properties(major=-1, date="20191019", release=0, candidate=1)
        + api.expect_exception("AssertionError")
    )
    yield (
        api.status_check.test("major_digits_exceeds", status="infra_failure")
        + api.properties(major=10, date="20191019", release=0, candidate=1)
        + api.expect_exception("AssertionError")
    )
    yield (
        api.status_check.test("short_date", status="infra_failure")
        + api.properties(major=0, date="2019", release=0, candidate=1)
        + api.expect_exception("AssertionError")
    )
    yield (
        api.status_check.test("long_date", status="infra_failure")
        + api.properties(major=0, date="2019101920", release=0, candidate=1)
        + api.expect_exception("AssertionError")
    )
    yield (
        api.status_check.test("negative_release", status="infra_failure")
        + api.properties(major=0, date="20191019", release=-1, candidate=1)
        + api.expect_exception("AssertionError")
    )
    yield (
        api.status_check.test("zero_candidate", status="infra_failure")
        + api.properties(major=0, date="20191019", release=0, candidate=0)
        + api.expect_exception("AssertionError")
    )
    yield (
        api.status_check.test("negative_candidate", status="infra_failure")
        + api.properties(major=0, date="20191019", release=0, candidate=-1)
        + api.expect_exception("AssertionError")
    )
