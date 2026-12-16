# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import baking_delay as baking_delay_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    baking_delay: baking_delay_module.API
    properties: properties_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS) -> None:
    readonly_override = api.properties.get("readonly_override", None)
    resolved = api.baking_delay._resolve_readonly(readonly_override)
    api.step.empty("resolved readonly", step_text=str(resolved))


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def build_with_bucket(bucket: str) -> recipe_test_api.TestData:
        return api.buildbucket.try_build(
            project="fuchsia",
            bucket=bucket,
            builder="my-builder",
        )

    yield (
        api.test("local_run")  # No buildbucket, defaults to read-only
        + api.post_process(post_process.StepTextEquals, "resolved readonly", "True")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("try_bucket")
        + build_with_bucket("try")
        + api.post_process(post_process.StepTextEquals, "resolved readonly", "True")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("dev_bucket")
        + build_with_bucket("global.dev.ci")
        + api.post_process(post_process.StepTextEquals, "resolved readonly", "True")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("shadow_bucket")
        + build_with_bucket("global.ci.shadow")
        + api.post_process(post_process.StepTextEquals, "resolved readonly", "True")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("prod_ci_bucket")
        + build_with_bucket("global.ci")
        + api.post_process(post_process.StepTextEquals, "resolved readonly", "False")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("prod_rollers_bucket")
        + build_with_bucket("global.rollers")
        + api.post_process(post_process.StepTextEquals, "resolved readonly", "False")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("prod_ci_override_true")
        + build_with_bucket("global.ci")
        + api.properties(readonly_override=True)
        + api.post_process(post_process.StepTextEquals, "resolved readonly", "True")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("try_override_false_ignored")
        + build_with_bucket("try")
        + api.properties(readonly_override=False)
        + api.post_process(post_process.StepTextEquals, "resolved readonly", "True")
        + api.post_process(post_process.DropExpectation)
    )
