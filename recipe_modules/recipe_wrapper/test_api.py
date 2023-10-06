# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.recipe_modules.fuchsia.recipe_wrapper import properties as properties_pb2
from recipe_engine import recipe_test_api


class RecipeWrapperTestApi(recipe_test_api.RecipeTestApi):
    def properties(
        self,
        deferred_steps_dir=None,
    ):
        return self.m.properties(
            **{
                "$fuchsia/recipe_wrapper": properties_pb2.InputProperties(
                    deferred_steps_dir=deferred_steps_dir,
                )
            }
        )
