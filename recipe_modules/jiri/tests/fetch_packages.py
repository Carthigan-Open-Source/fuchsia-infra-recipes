# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import jiri as jiri_module
from RECIPE_MODULES.recipe_engine import context as context_module, path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    jiri: jiri_module.API
    path: path_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    jiri: jiri_module.TEST_API


def RunSteps(api: DEPS) -> None:
    with api.context(cwd=api.path.start_dir):
        api.jiri.fetch_packages(
            local_manifest_projects=["fuchsia"],
            packages_to_skip=("pkg/a", "pkg/b"),
            timeout_mins=100,
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.post_process(
            post_process.StepCommandContains,
            "jiri fetch-packages",
            [
                "fetch-packages",
                "-attempts=3",
                "-fetch-packages-timeout=100",
                "-local-manifest-project=fuchsia",
                "-package-to-skip=pkg/a",
                "-package-to-skip=pkg/b",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("cipd_verify_error", status="FAILURE")
        + api.step_data(
            "jiri fetch-packages",
            retcode=api.jiri.EnsureFileVerificationError.EXIT_CODE,
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("other_error", status="FAILURE")
        + api.step_data("jiri fetch-packages", retcode=1)
        + api.post_process(post_process.DropExpectation)
    )
