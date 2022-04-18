# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api


class TreeStatusTestApi(recipe_test_api.RecipeTestApi):
    def get(self, state="open"):
        return self.step_data("get current tree status", self.status_step_data(state))

    def status_step_data(self, state="open"):
        return self.m.json.output_stream(
            {
                "general_state": state,
                "date": "2020-12-01 23:07:06.234",
                "username": "user@example.com",
            }
        )
