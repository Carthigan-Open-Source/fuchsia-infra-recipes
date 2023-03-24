# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Allow tests to assert recipe success or failure.

TODO(crbug/1010715) Remove this and use functionality in core recipe
engine.
"""

from recipe_engine import recipe_test_api


class StatusCheckTestApi(recipe_test_api.RecipeTestApi):
    def test(self, name, status="SUCCESS"):
        if " " in name:  # pragma: no cover
            raise Exception(
                f"Invalid recipe test name {name!r}. Test names should use underscores, not spaces. See http://go/fuchsia-recipe-docs#test-case-naming"
            )
        return super().test(name, status=status.upper())
