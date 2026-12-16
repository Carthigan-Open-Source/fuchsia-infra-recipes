# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import git as git_module
from RECIPE_MODULES.recipe_engine import step as step_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    git: git_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    git: git_module.TEST_API


def RunSteps(api: DEPS) -> None:
    rev = api.git.get_remote_ref(
        "https://fuchsia.googlesource.com/test_repo",
        "refs/changes/45/12345/2",
    )
    api.step.empty("result").presentation.properties["rev"] = rev


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("found")
        + api.git.get_remote_ref("git ls-remote", "abcdef")
        + api.post_process(
            post_process.StepCommandEquals,
            "git ls-remote",
            [
                "git",
                "ls-remote",
                "https://fuchsia.googlesource.com/test_repo",
                "refs/changes/45/12345/2",
            ],
        )
        + api.post_process(post_process.PropertyEquals, "rev", "abcdef")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("not_found")
        + api.git.get_remote_ref("git ls-remote", "")
        + api.post_process(post_process.PropertyEquals, "rev", "")
        + api.post_process(post_process.DropExpectation)
    )
