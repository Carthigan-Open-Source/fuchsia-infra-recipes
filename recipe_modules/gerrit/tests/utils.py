# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2

from RECIPE_MODULES.fuchsia import gerrit as gerrit_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit: gerrit_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API


def RunSteps(api: DEPS) -> None:
    # Test host_basename
    assert (
        api.gerrit.host_basename("https://fuchsia-review.googlesource.com/fuchsia")
        == "fuchsia"
    )
    assert api.gerrit.host_basename("fuchsia-review.googlesource.com") == "fuchsia"
    assert api.gerrit.host_basename("fuchsia.googlesource.com") == "fuchsia"

    # Test normalize_host
    assert api.gerrit.normalize_host("fuchsia") == "fuchsia-review.googlesource.com"
    assert (
        api.gerrit.normalize_host("https://fuchsia-review.googlesource.com")
        == "fuchsia-review.googlesource.com"
    )

    # Test host_from_remote_url and project_from_remote_url
    assert (
        api.gerrit.host_from_remote_url("fuchsia.googlesource.com/foo")
        == "fuchsia-review.googlesource.com"
    )
    assert api.gerrit.project_from_remote_url("fuchsia.googlesource.com/foo") == "foo"

    # Test resolve_change
    gerrit_change = common_pb2.GerritChange(
        host="fuchsia-review.googlesource.com",
        project="foo",
        change=12345,
        patchset=2,
    )
    url, ref = api.gerrit.resolve_change(gerrit_change)
    assert url == "https://fuchsia.googlesource.com/foo", url
    assert ref == "refs/changes/45/12345/2", ref

    # Test parse_change_url and change_link
    pres = api.step.empty("link").presentation
    pres.links["12345"] = api.gerrit.change_link(12345, host="fuchsia")
    change = api.gerrit.parse_change_url(pres.links["12345"])
    assert change is not None
    assert change.host == "fuchsia-review.googlesource.com", change.host
    assert change.change == 12345, change.change
    assert change.patchset == 0, change.patchset

    pres.links["12345-2"] = api.gerrit.change_link(12345, 2, host="fuchsia")
    change = api.gerrit.parse_change_url(pres.links["12345-2"])
    assert change is not None
    assert change.host == "fuchsia-review.googlesource.com", change.host
    assert change.change == 12345, change.change
    assert change.patchset == 2, change.patchset

    pres.links["other-12345"] = api.gerrit.change_link(12345, host="other")
    change = api.gerrit.parse_change_url(pres.links["other-12345"])
    assert change is not None
    assert change.host == "other-review.googlesource.com", change.host
    assert change.change == 12345, change.change
    assert change.patchset == 0, change.patchset

    # Test change_link with implicit host inference (utilizing Buildbucket context)
    pres.links["implicit-host-change"] = api.gerrit.change_link(54321)
    change = api.gerrit.parse_change_url(pres.links["implicit-host-change"])
    assert change is not None
    assert change.change == 54321, change.change

    change = api.gerrit.parse_change_url("invalid-gerrit-url")
    assert change is None, change

    # Test is_internal_host
    assert api.gerrit.is_internal_host("googleplex-private")
    assert api.gerrit.is_internal_host("foo-private")
    assert api.gerrit.is_internal_host("foo-internal")
    assert api.gerrit.is_internal_host("foo-sandbox")
    assert api.gerrit.is_internal_host("foo-restricted")
    assert api.gerrit.is_internal_host("googleplex-foo")
    assert not api.gerrit.is_internal_host("foo-googleplex-bar")
    assert not api.gerrit.is_internal_host("foo-private-bar")
    assert not api.gerrit.is_internal_host("foo-internal-bar")
    assert not api.gerrit.is_internal_host("foo-sandbox-bar")
    assert not api.gerrit.is_internal_host("foo-restricted-bar")
    assert not api.gerrit.is_internal_host("private-foo")
    assert not api.gerrit.is_internal_host("foo-googleplex")


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.buildbucket.try_build(
            project="manifest",
            git_repo="https://fuchsia.googlesource.com/manifest",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("ci")
        + api.buildbucket.ci_build(
            project="manifest",
            git_repo="https://fuchsia.googlesource.com/manifest",
        )
        + api.post_process(post_process.DropExpectation)
    )
