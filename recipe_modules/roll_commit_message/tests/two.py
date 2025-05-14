# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/roll_commit_message",
    "recipe_engine/step",
]


def RunSteps(api):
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


def GenTests(api):
    yield api.buildbucket_util.test("basic")
