# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    roll_commit_message as roll_commit_message_module,
)
from RECIPE_MODULES.recipe_engine import step as step_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    roll_commit_message: roll_commit_message_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API


def RunSteps(api: DEPS) -> None:
    api.roll_commit_message.package(
        ["foo", "bar"],
        "version:2",
        old_version="version:1",
    )
    api.roll_commit_message.package(
        ["foo", "bar"],
        "version:2",
        old_version="version:1",
        dry_run=True,
        extra_commit_message_content="playbook link",
    )

    roll = api.roll_commit_message.test_api.Roll(
        short_name="short_name",
        header="header",
        body="body",
        footer="footer",
    )
    message = api.roll_commit_message.format(
        roll,
        commit_divider="test comment",
        send_comment=True,
    )
    roll2 = api.roll_commit_message.test_api.Roll(
        short_name="short_name2",
        header="header2",
        body="body2",
        footer="footer2",
    )
    repos_using_commit_divider = {roll.short_name(): True}
    multi_roll_with_divider_message = api.roll_commit_message.format(
        roll,
        roll2,
        commit_divider="test comment",
        send_comment=True,
    )
    multi_roll_without_divider_message = api.roll_commit_message.format(
        roll,
        roll2,
        commit_divider="test comment",
        repos_using_commit_divider=repos_using_commit_divider,
        send_comment=True,
    )
    roll_with_divider_message = api.roll_commit_message.format(
        roll,
        commit_divider="test comment",
        repos_using_commit_divider=repos_using_commit_divider,
        send_comment=True,
    )
    roll_without_divider_message = api.roll_commit_message.format(
        roll2,
        commit_divider="test comment",
        repos_using_commit_divider=repos_using_commit_divider,
        send_comment=True,
    )
    pres = api.step.empty("commit message").presentation
    pres.logs["commit message"] = message
    pres.logs["multi-roll with divider commit message"] = (
        multi_roll_with_divider_message
    )
    pres.logs["multi-roll without divider commit message"] = (
        multi_roll_without_divider_message
    )
    pres.logs["single roll with divider commit message"] = roll_with_divider_message
    pres.logs["single roll without divider commit message"] = (
        roll_without_divider_message
    )
    pres.properties["rolls"] = [roll.output_property()]

    api.roll_commit_message.multi_packages(
        changed_packages=[
            {
                "name": "fuchsia/third_party/clang/${platform}",
                "old_version": "git_revision:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "new_version": "git_revision:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            },
            {
                "name": "fuchsia/third_party/clang/linux-arm64",
                "old_version": "git_revision:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "new_version": "git_revision:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            },
        ],
        dry_run=False,
    )

    api.roll_commit_message.multi_packages(
        changed_packages=[
            {
                "name": "fuchsia/third_party/clang/${platform}",
                "old_version": "git_revision:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "new_version": "git_revision:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            },
            {
                "name": "fuchsia/third_party/clang/linux-arm64",
                "old_version": "git_revision:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "new_version": "git_revision:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            },
        ],
        dry_run=True,
        extra_commit_message_content="playbook link",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.buildbucket_util.test("basic")
