# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import gerrit as gerrit_module
from RECIPE_MODULES.recipe_engine import buildbucket as buildbucket_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit: gerrit_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API


def RunSteps(api: DEPS) -> None:
    change_details = {
        "id": "project~branch~Iabcdef",
        "current_revision_number": 2,
        "messages": [
            {
                "_revision_number": 1,
                "tag": "some-tag",
                "message": "old comment",
            },
            {
                "_revision_number": 2,
                "tag": "other-tag",
                "message": "other comment",
            },
        ],
    }

    # Case 1: dry_run = True
    # Expected to produce step: "dry run, sending comments"
    api.gerrit.ensure_patchset_comment(
        "ensure comment dry run",
        change_details,
        "fuchsia-review.googlesource.com",
        "my comment",
        "my-tag",
        dry_run=True,
    )

    # Case 2: dry_run = False, tag not present
    # Expected to produce step: "ensure comment not present"
    api.gerrit.ensure_patchset_comment(
        "ensure comment not present",
        change_details,
        "fuchsia-review.googlesource.com",
        "my comment",
        "my-tag",
        dry_run=False,
    )

    # Case 3: dry_run = False, tag present on current revision
    # Expected to produce NO step.
    change_details_with_tag = {
        "id": "project~branch~Iabcdef",
        "current_revision_number": 2,
        "messages": [
            {
                "_revision_number": 2,
                "tag": "my-tag",
                "message": "my comment",
            },
        ],
    }
    api.gerrit.ensure_patchset_comment(
        "ensure comment present",
        change_details_with_tag,
        "fuchsia-review.googlesource.com",
        "my comment",
        "my-tag",
        dry_run=False,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.buildbucket.try_build(
            project="manifest",
            git_repo="https://fuchsia.googlesource.com/manifest",
        )
        + api.post_check(post_process.MustRun, "ensure comment dry run")
        + api.post_check(post_process.MustRun, "ensure comment not present")
        + api.post_check(post_process.DoesNotRun, "ensure comment present")
        + api.post_process(post_process.DropExpectation)
    )
