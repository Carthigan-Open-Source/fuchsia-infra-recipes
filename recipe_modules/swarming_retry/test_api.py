# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api


class FuchsiaSwarmingRetryTestApi(recipe_test_api.RecipeTestApi):

  def task_result(self,
                  name,
                  index,
                  failed=False,
                  incomplete=False,
                  timed_out=False):
    task_id = '%s-%s' % (name, index)

    failed = failed or timed_out

    state = self.m.swarming.TaskState.COMPLETED
    if incomplete:
      state = None
      name = None
    elif timed_out:
      state = self.m.swarming.TaskState.TIMED_OUT

    return self.m.swarming.task_result(
        id=task_id,
        name=name,
        state=state,
        failure=failed,
    )

  # These three methods are just for convenience to make tests more readable.
  def incomplete_task(self, name, index):
    return self.task_result(name, index, incomplete=True)

  def failed_task(self, name, index):
    return self.task_result(name, index, failed=True)

  def timed_out_task(self, name, index):
    return self.task_result(name, index, timed_out=True)

  def passed_task(self, name, index):
    return self.task_result(name, index)

  def collect_data(self, results, iteration=0):
    return self.override_step_data('launch/collect.%d.collect' % iteration,
                                   self.m.swarming.collect(results))
