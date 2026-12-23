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
    assert isinstance(
        api.roll_commit_message.test_api, roll_commit_message_module.TEST_API
    )
    roll1 = api.roll_commit_message.test_api.Roll(
        short_name="short_name_1",
        header="header_1",
        body="body_1",
        footer="footer_1",
    )

    roll2 = api.roll_commit_message.test_api.Roll(
        short_name="short_name_2",
        header="header_2",
        body="body_2",
        footer="footer_2",
    )

    message = api.roll_commit_message.format(
        roll1,
        roll2,
        commit_divider="test comment",
        send_comment=True,
    )
    pres = api.step.empty("commit message").presentation
    pres.logs["commit message"] = message

    roll3 = api.roll_commit_message.test_api.Roll(
        short_name="short_name_1",
        header="header_3",
        body="body_3",
        footer="footer_3",
    )

    duplicate_message = api.roll_commit_message.format(
        roll1,
        roll2,
        roll3,
        commit_divider="test comment",
        send_comment=True,
    )
    pres_dup = api.step.empty("duplicate commit message").presentation
    pres_dup.logs["commit message"] = duplicate_message


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.buildbucket_util.test("basic")
