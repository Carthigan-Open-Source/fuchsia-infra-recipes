# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Example recipe for auto-rolling a stack of commits."""

from __future__ import annotations

import functools

from PB.recipe_modules.fuchsia.auto_roller.tests.multi_commit import InputProperties

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/git_checkout",
    "recipe_engine/buildbucket",
    "recipe_engine/file",
    "recipe_engine/properties",
]

INLINE_PROPERTIES_PROTO = """
import "recipe_modules/fuchsia/auto_roller/options.proto";

message InputProperties {
  // Remote repository.
  string remote = 1;

  // Options for creating and landing roll CLs.
  recipe_modules.fuchsia.auto_roller.Options roll_options = 2;
}
"""

PROPERTIES = InputProperties


def RunSteps(api, props):
    checkout_dir, _ = api.git_checkout(props.remote)

    def edit(num):
        api.file.write_text(f"write {num}.txt", checkout_dir / f"{num}.txt", "data")
        return f"Create {num}.txt", None

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=checkout_dir,
        edits=[functools.partial(edit, num) for num in range(10)],
    )
    return api.auto_roller.raw_result(change)


def GenTests(api):
    remote = "https://fuchsia.googlesource.com/foo"
    yield (
        api.buildbucket.test("basic")
        + api.properties(
            remote=remote,
            roll_options=api.auto_roller.Options(
                remote=remote,
                commit_untracked=True,
                force_submit=True,
            ),
        )
    )
