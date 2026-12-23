# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from __future__ import annotations

from recipe_engine import recipe_test_api


class TestFiltererTestApi(recipe_test_api.RecipeTestApi):
    def mock_generate_filtered_files(
        self, skipped_shards: list, filtered_task_requests: list, nesting: str = ""
    ) -> recipe_test_api.TestData:
        prefix = f"{nesting}." if nesting else ""
        step_name = prefix + "check for skippable tests"
        return self.step_data(
            step_name,
            self.m.json.output(skipped_shards, name="skipped_shards"),
            self.m.json.output(filtered_task_requests, name="filtered_task_requests"),
        )
