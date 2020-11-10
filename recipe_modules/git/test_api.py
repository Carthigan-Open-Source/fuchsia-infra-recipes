# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.


from recipe_engine import recipe_test_api


class GitTestApi(recipe_test_api.RecipeTestApi):
    def get_remote_branch_head(self, step_name, revision):
        return self.step_data(step_name, stdout=self.m.raw_io.output_text(revision))
