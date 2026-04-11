# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from __future__ import annotations

from recipe_engine import recipe_test_api, step_data


class TestFiltererTestApi(recipe_test_api.RecipeTestApi):
    def mock_generate_filtered_files(
        self, skipped_shards: str, filtered_task_requests: str, nesting: str = ""
    ) -> step_data.StepData:
        prefix = f"{nesting}." if nesting else ""
        return self.step_data(
            prefix + "load skipped shards", self.m.file.read_json(skipped_shards)
        ) + self.step_data(
            prefix + "load filtered task requests",
            self.m.file.read_json(filtered_task_requests),
        )
