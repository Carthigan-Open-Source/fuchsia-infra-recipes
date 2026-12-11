# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import toolchain as toolchain_module
from RECIPE_MODULES.recipe_engine import buildbucket as buildbucket_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    toolchain: toolchain_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API


def RunSteps(api: DEPS) -> None:
    # No-op when builders is empty or None.
    api.toolchain.trigger_next_stage(
        toolchain_name="rust_toolchain",
        builders=None,
        step_name="skipped none",
    )
    api.toolchain.trigger_next_stage(
        toolchain_name="rust_toolchain",
        builders=[],
        step_name="skipped empty",
    )

    # Inherit gitiles_commit and attach prefixed CAS properties.
    api.toolchain.trigger_next_stage(
        toolchain_name="rust_toolchain",
        builders=["crubit-latest-rust-latest-linux-x64"],
        bucket="toolchain.ci",
        properties={
            "rust_revision": "aaaa",
            "llvm_revision": "bbbb",
        },
        cas_digest="deadbeef/123",
        cas_property_prefix="rust_",
        git_repository_info="https://rust.googlesource.com/rust",
        git_revision_info="aaaa",
    )

    # Explicit gitiles_commit without CAS properties.
    api.toolchain.trigger_next_stage(
        toolchain_name="clang_toolchain",
        builders=["clang-prod-unbounded-trigger"],
        bucket="prod",
        gitiles_repository="https://llvm.googlesource.com/llvm-project",
        gitiles_revision="bbbb",
        step_name="schedule clang next stage",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def check_triggers(check: Any, step_odict: Any) -> None:
        rust_req = json.loads(step_odict["schedule next stage toolchain build"].stdin)[
            "requests"
        ][0]["scheduleBuild"]
        check(rust_req["builder"]["bucket"] == "toolchain.ci")
        check(rust_req["builder"]["builder"] == "crubit-latest-rust-latest-linux-x64")
        check(rust_req["properties"]["rust_revision"] == "aaaa")
        check(rust_req["properties"]["llvm_revision"] == "bbbb")
        check(rust_req["properties"]["rust_cas_digest"] == "deadbeef/123")
        check("rust_cas_instance" in rust_req["properties"])
        check(
            rust_req["properties"]["rust_toolchain"]
            == {
                "git_repository": "https://rust.googlesource.com/rust",
                "git_revision": "aaaa",
            }
        )
        check(rust_req["gitilesCommit"]["project"] == "project")

        clang_req = json.loads(step_odict["schedule clang next stage"].stdin)[
            "requests"
        ][0]["scheduleBuild"]
        check(clang_req["builder"]["bucket"] == "prod")
        check(clang_req["builder"]["builder"] == "clang-prod-unbounded-trigger")
        check("cas_digest" not in clang_req["properties"])
        check("cas_instance" not in clang_req["properties"])
        check(
            clang_req["properties"]["clang_toolchain"]
            == {
                "git_repository": "https://llvm.googlesource.com/llvm-project",
                "git_revision": "bbbb",
            }
        )
        check(clang_req["gitilesCommit"]["host"] == "llvm.googlesource.com")
        check(clang_req["gitilesCommit"]["project"] == "llvm-project")
        check(clang_req["gitilesCommit"]["id"] == "bbbb")

    yield (
        api.test("basic")
        + api.buildbucket.ci_build()
        + api.post_check(post_process.DoesNotRun, "skipped none", "skipped empty")
        + api.post_check(check_triggers)
        + api.post_process(post_process.DropExpectation)
    )
