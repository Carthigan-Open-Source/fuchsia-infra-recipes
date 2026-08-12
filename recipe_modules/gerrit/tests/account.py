# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine import post_process

DEPS = [
    "fuchsia/gerrit",
    "recipe_engine/buildbucket",
]


def RunSteps(api):
    api.gerrit.account_query(
        "query accounts", "email:nobody@google.com", query_params=["DETAILS"]
    )


def GenTests(api):
    yield (
        api.test("basic")
        + api.buildbucket.try_build(
            project="manifest",
            git_repo="https://fuchsia.googlesource.com/manifest",
        )
        + api.post_check(post_process.MustRun, "query accounts")
        + api.post_process(post_process.DropExpectation)
    )
