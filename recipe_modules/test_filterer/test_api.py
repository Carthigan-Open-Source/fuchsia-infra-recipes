# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from __future__ import annotations

from recipe_engine import recipe_test_api


class TestFiltererTestApi(recipe_test_api.RecipeTestApi):
    def mock_generate_filtered_files(
        self, nesting, skipped_shards, filtered_task_requests
    ):
        prefix = f"{nesting}." if nesting else ""
        return self.step_data(
            prefix + "load skipped shards", self.m.file.read_json(skipped_shards)
        ) + self.step_data(
            prefix + "load filtered task requests",
            self.m.file.read_json(filtered_task_requests),
        )
