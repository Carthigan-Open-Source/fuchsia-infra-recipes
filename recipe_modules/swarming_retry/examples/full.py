# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    'infra/swarming_retry',
    'recipe_engine/json',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

PROPERTIES = {
}


def create_task(api, name):

  class Task(api.swarming_retry.Task):

    def __init__(self, *args, **kwargs):
      super(Task, self).__init__(*args, **kwargs)
      self._index = 0

    def launch(self):
      attempt = api.swarming_retry.Attempt(
          index=len(self.attempts),
          host='testhost',
          task_id='%s-%s' % (self.name, self._index),
      )
      step = api.step('launch %s' % self.name, None)
      step.presentation.step_summary_text = attempt.task_id

      self._index += 1
      self.attempts.append(attempt)
      return attempt

  return Task(name=name)


def RunSteps(api):

  tasks = {
      'pass': create_task(api=api, name='pass'),
      'flake': create_task(api=api, name='flake'),
      'fail': create_task(api=api, name='fail'),
      'pass_long': create_task(api=api, name='pass_long'),
      'flake_long': create_task(api=api, name='flake_long'),
      'fail_long': create_task(api=api, name='fail_long'),
  }

  api.swarming_retry.run_tasks(tasks)
  api.swarming_retry.present_tasks(tasks)
  api.swarming_retry.raise_failures(tasks)


def GenTests(api):

  def task_result(name, index, failed=False, incomplete=False):
    task_id = '%s-%s' % (name, index)
    return api.swarming.task_result(
        id=task_id,
        name=None if incomplete else name,
        state=None if incomplete else api.swarming.TaskState.COMPLETED,
        failure=failed,
    )

  # These are just convenience functions to make tests more readable.
  def incomplete(name, index):
    return task_result(name, index, incomplete=True)

  def failed(name, index):
    return task_result(name, index, failed=True)

  def passed(name, index):
    return task_result(name, index)

  def collect_data(results, n=0):
    return api.override_step_data('launch/collect.%s.collect.collect' % n,
                                  api.swarming.collect(results))

  yield (
      api.swarming_retry.test('full_test') +
      collect_data([passed('pass', 0),
                    failed('flake', 0),
                    failed('fail', 0)], n=0) +
      collect_data([passed('flake', 1),
                    failed('fail', 0)], n=1) +
      collect_data([incomplete('pass_long', 0),
                    incomplete('flake_long', 0),
                    incomplete('fail_long', 0)], n=2) +
      collect_data([], n=3) +
      collect_data([passed('pass_long', 0)], n=4) +
      collect_data([failed('flake_long', 0)], n=5) +
      collect_data([failed('fail_long', 0)], n=6) +
      collect_data([], n=7) +
      collect_data([], n=8) +
      collect_data([passed('flake_long', 1)], n=9) +
      collect_data([failed('fail_long', 1)], n=10))  # yapf: disable
