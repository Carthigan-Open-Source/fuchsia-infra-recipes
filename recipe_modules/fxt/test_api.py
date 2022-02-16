# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api


class FxtTestApi(recipe_test_api.RecipeTestApi):
    def orchestrate_fxt_tests(
        self, launch_step_name, launch_test_data, monitor_step_name, monitor_success
    ):
        return (
            self._launch(
                launch_step_name,
                launch_test_data,
            )
            + self._monitor(monitor_step_name, monitor_success)
        )

    def _launch(self, step_name, test_data):
        return self.step_data(step_name, self.m.json.output(test_data))

    def _monitor(self, step_name, success):
        return self.step_data(step_name, retcode=0 if success else 1)
