# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import gitiles as gitiles_module
from RECIPE_MODULES.recipe_engine import step as step_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gitiles: gitiles_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    gitiles: gitiles_module.TEST_API


def RunSteps(api: DEPS) -> None:
    url = "https://fuchsia.googlesource.com/fuchsia?format=TEXT"
    for ref in ("refs/heads/A", "refs/heads/B"):
        api.gitiles.log(url, ref, limit=10)

    logs = api.gitiles.log(
        "https://fuchsia.googlesource.com/fuchsia",
        ref,
        limit=10,
        step_name="test_data logs",
        test_data=[{"id": str(i) * 40} for i in range(10)],
    )

    api.step.empty(f"len logs {len(logs)}")

    data = api.gitiles.fetch(
        host="host.com",
        project="project",
        path="OWNERS",
        test_data=b"will be overridden",
    )
    assert data.decode() == "foobar"


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.gitiles.log("gitiles log: refs/heads/A", "A")
        + api.gitiles.log(
            "gitiles log: refs/heads/B",
            "B",
            add_change_id=True,
            extra_footers={"Extra-Footer": "value"},
        )
        + api.gitiles.fetch("fetch", b"foobar")
        + api.post_process(post_process.MustRun, "len logs 10")
    )
