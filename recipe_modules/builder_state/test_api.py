# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import Any

from recipe_engine import recipe_test_api


class BuilderStateTestApi(recipe_test_api.RecipeTestApi):
    def __call__(
        self, state: Any, prefix: str | None = None
    ) -> recipe_test_api.TestData:
        previous_run = self.m.buildbucket.ci_build_message()
        previous_run.output.properties["state"] = self.m.json.dumps(state)

        step_name = "fetch previous build state"
        if prefix:
            step_name = f"{prefix.rstrip('.')}.{step_name}"

        return self.m.buildbucket.simulated_search_results(
            [self.m.buildbucket.ci_build_message(), previous_run],
            step_name=step_name,
        )
