# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import git_cherry_pick_util as git_cherry_pick_util_module
from RECIPE_MODULES.recipe_engine import (
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    git_cherry_pick_util: git_cherry_pick_util_module.API
    path: path_module.API
    properties: properties_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


def RunSteps(api: DEPS) -> None:
    def should_skip(
        commit_info: git_cherry_pick_util_module.api.CommitInfo,
    ) -> tuple[bool, str]:
        if (
            "skip" in commit_info.subject
            or "skip" in commit_info.commit_msg
            or "skip" in commit_info.author
        ):
            return True, "Skipped commit"
        return False, ""

    api.git_cherry_pick_util.get_cherry_pairs(
        api.path.start_dir,
        "feature",
        "main",
        included_in_branch=api.properties.get("included_in_branch"),
        earliest_revision=api.properties.get("earliest_revision"),
        exclude_copybara=api.properties.get("exclude_copybara", False),
        should_skip=should_skip if api.properties.get("use_should_skip") else None,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic") + api.post_process(post_process.DropExpectation)

    yield (
        api.test("earliest_revision_skip_earlier")
        + api.properties(
            earliest_revision="2222222222222222222222222222222222222222",
        )
        + api.step_data(
            "git cherry",
            api.raw_io.stream_output_text(
                "+ 1111111111111111111111111111111111111111\n"
                "+ 2222222222222222222222222222222222222222"
            ),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("earliest_revision_no_commits")
        + api.properties(
            earliest_revision="3333333333333333333333333333333333333333",
        )
        + api.step_data(
            "git cherry",
            api.raw_io.stream_output_text(""),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("change_id_in_dest_branch")
        + api.step_data(
            "check if bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb is in main",
            retcode=1,
        )
        + api.step_data(
            "check change-id in main for bbbbbbb",
            api.raw_io.stream_output_text("cccccccccccccccccccccccccccccccccccccccc"),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cherry-pick plan",
            "Found 0 commit(s) to cherry-pick. Skipping 1 commit(s).",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("exclude_copybara")
        + api.properties(exclude_copybara=True)
        + api.step_data(
            "get commit message for bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            api.raw_io.stream_output_text("subject\n\nGitOrigin-RevId: 12345"),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cherry-pick plan",
            "Found 0 commit(s) to cherry-pick. Skipping 1 commit(s).",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("included_in_branch_cherry_pick")
        + api.properties(included_in_branch="release_branch")
        + api.step_data(
            "check if bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb is in main",
            retcode=1,
        )
        + api.step_data(
            "git cherry release_branch",
            api.raw_io.stream_output_text(
                "- bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb mock subject"
            ),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("included_in_branch_change_id")
        + api.properties(included_in_branch="release_branch")
        + api.step_data(
            "check if bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb is in main",
            retcode=1,
        )
        + api.step_data(
            "check if bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb is in release_branch",
            retcode=1,
        )
        + api.step_data(
            "get commit message for bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            api.raw_io.stream_output_text("subject\n\nChange-Id: I12345"),
        )
        + api.step_data(
            "check change-id in release_branch for bbbbbbb",
            api.raw_io.stream_output_text("cccccccccccccccccccccccccccccccccccccccc"),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("included_in_branch_not_included")
        + api.properties(included_in_branch="release_branch")
        + api.step_data(
            "check if bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb is in main",
            retcode=1,
        )
        + api.step_data(
            "check if bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb is in release_branch",
            retcode=1,
        )
        + api.step_data(
            "check change-id in release_branch for bbbbbbb",
            api.raw_io.stream_output_text(""),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("should_skip")
        + api.properties(use_should_skip=True)
        + api.step_data(
            "git cherry",
            api.raw_io.stream_output_text(
                "+ 1111111111111111111111111111111111111111 skip subject\n"
                "+ 2222222222222222222222222222222222222222"
            ),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "check if 1111111111111111111111111111111111111111 is in main",
        )
        + api.step_data(
            "check if 2222222222222222222222222222222222222222 is in main",
            retcode=1,
        )
        + api.post_process(
            post_process.DoesNotRun,
            "get commit message for 1111111111111111111111111111111111111111",
        )
        + api.post_process(post_process.DropExpectation)
    )
