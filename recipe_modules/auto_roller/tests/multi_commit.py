# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Example recipe for auto-rolling a stack of commits."""

from __future__ import annotations

import functools
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.auto_roller.tests.multi_commit import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    git_checkout as git_checkout_module,
)
from RECIPE_MODULES.recipe_engine import (
    file as file_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    properties: properties_module.TEST_API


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


def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult:
    checkout_dir, _ = api.git_checkout(props.remote)

    def edit(num: int) -> tuple[str, None]:
        api.file.write_text(f"write {num}.txt", checkout_dir / f"{num}.txt", "data")
        return f"Create {num}.txt", None

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=checkout_dir,
        edits=[functools.partial(edit, num) for num in range(10)],
    )
    return api.auto_roller.raw_result(change)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    remote = "https://fuchsia.googlesource.com/foo"

    # Each edit becomes its own commit, and the whole stack is pushed at once
    # and force-submitted.
    yield (
        api.auto_roller.test("basic")
        + api.properties(
            InputProperties(
                remote=remote,
                roll_options=api.auto_roller.Options(
                    remote=remote,
                    commit_untracked=True,
                    force_submit=True,
                ),
            )
        )
        + api.post_check(post_process.MustRun, "git commit (10)")
        + api.post_check(post_process.DoesNotRun, "git commit (11)", "git push (2)")
        + api.post_check(post_process.MustRun, "git push", "force-submit change")
        + api.auto_roller.summary(r"^Roll succeeded\.")
        + api.post_process(post_process.DropExpectation)
    )
