# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/git_roll_util",
    "fuchsia/gitiles",
    "fuchsia/roll_commit_message",
    "recipe_engine/step",
]


def RunSteps(api):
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


def GenTests(api):
    DEFAULT_NEW_REV = "fc4dc762688d2263b254208f444f5c0a4b91bc07"

    def test(name, *args, **kwargs):
        kwargs.setdefault("revision", DEFAULT_NEW_REV)
        return api.buildbucket_util.test(name, *args, **kwargs)

    yield (
        test("basic")
        + api.gitiles.log("log foobar1", "A", add_change_id=True)
        + api.gitiles.log("log foobar2", "A", add_change_id=True)
    )
