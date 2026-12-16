# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine import recipe_test_api


class KytheTestApi(recipe_test_api.RecipeTestApi):
    def valid(self) -> recipe_test_api.TestData:
        return self.step_data("validate kzip", stdout=self.m.json.output({}))

    def invalid(self) -> recipe_test_api.TestData:
        return self.step_data(
            "validate kzip",
            stdout=self.m.json.output({"critical_kzip_errors": ["error"]}),
        )
