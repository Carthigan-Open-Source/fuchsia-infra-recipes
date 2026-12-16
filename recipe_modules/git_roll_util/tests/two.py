# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    git_roll_util as git_roll_util_module,
    gitiles as gitiles_module,
    roll_commit_message as roll_commit_message_module,
)
from RECIPE_MODULES.recipe_engine import step as step_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    git_roll_util: git_roll_util_module.API
    roll_commit_message: roll_commit_message_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    gitiles: gitiles_module.TEST_API


def RunSteps(api: DEPS) -> None:
    roll1 = api.git_roll_util.get_roll(
        repo_url="test_repo_1",
        repo_short_name="foobar1",
        old_rev="456",
        new_rev="123",
        gerrit_host="foobaz",
    )

    roll2 = api.git_roll_util.get_roll(
        repo_url="test_repo_2",
        repo_short_name="foobar2",
        old_rev="456",
        new_rev="123",
        gerrit_host="foobaz",
    )

    api.git_roll_util.get_author_override(roll1, roll2)
    message = api.roll_commit_message.format(
        roll1,
        roll2,
        commit_divider="test comment",
        send_comment=True,
    )
    pres = api.step.empty("commit message").presentation
    pres.logs["commit message"] = message

    api.git_roll_util.resolve_new_revision("test_repo_1", "123")
    api.git_roll_util.resolve_new_revision("test_repo_2", "abc")


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    DEFAULT_NEW_REV = "fc4dc762688d2263b254208f444f5c0a4b91bc07"

    def test(name: str, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        kwargs.setdefault("revision", DEFAULT_NEW_REV)
        return api.buildbucket_util.test(name, *args, **kwargs)

    yield (
        test("basic")
        + api.gitiles.log("log foobar1", "A", add_change_id=True)
        + api.gitiles.log("log foobar2", "A", add_change_id=True)
    )

    yield (
        test("single_commit")
        + api.gitiles.log("log foobar1", "A", n=1, add_change_id=True)
        + api.gitiles.log("log foobar2", "A", n=2, add_change_id=True)
        + api.post_check(
            lambda check, steps: check(
                "foobar1 83a7614..3e30158 (1 commit)"
                in steps["commit message"].logs["commit message"]
            )
        )
        + api.post_check(
            lambda check, steps: check(
                "foobar2 8675a52..3e30158 (2 commits)"
                in steps["commit message"].logs["commit message"]
            )
        )
        + api.post_process(post_process.DropExpectation)
    )
