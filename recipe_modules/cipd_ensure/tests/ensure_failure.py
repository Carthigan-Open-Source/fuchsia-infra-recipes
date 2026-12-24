# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import cipd_ensure as cipd_ensure_module
from RECIPE_MODULES.recipe_engine import (
    assertions as assertions_module,
    path as path_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    assertions: assertions_module.API
    cipd_ensure: cipd_ensure_module.API
    path: path_module.API


def RunSteps(api: DEPS) -> None:
    ensure_file_path = api.path.start_dir / "cipd.ensure"
    with api.assertions.assertRaises(api.cipd_ensure.CIPDEnsureError) as cm:
        api.cipd_ensure(ensure_file_path, "infra/tool/${platform}")
    # Re-raise so the test also verifies the engine treats it as INFRA_FAILURE.
    raise cm.exception


def GenTests(
    api: recipe_test_api.RecipeTestApi,
) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("ensure_tool_failure", status="INFRA_FAILURE")
        + api.step_data(
            "ensure infra/tool/${platform}.install infra/tool.ensure_installed",
            retcode=1,
        )
        + api.post_process(post_process.DropExpectation)
    )
