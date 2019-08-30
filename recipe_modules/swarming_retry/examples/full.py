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
      kwargs.setdefault('api', api)
      super(Task, self).__init__(*args, **kwargs)
      self._index = 0

    def launch(self):
      kwargs = {
          'index': len(self.attempts),
          'task_id': '%s-%s' % (self.name, self._index),
      }

      # This looks funny but it's needed to ensure coverage of
      # Attempt.task_ui_link.
      if self._index % 2 == 0:
        kwargs['host'] = 'testhost'
      else:
        kwargs['task_ui_link'] = (
            'https://testhost/task?id=%s' % kwargs['task_id'])

      attempt = api.swarming_retry.Attempt(**kwargs)
      step = api.step('launch %s' % self.name, None)
      step.presentation.step_summary_text = attempt.task_id

      self._index += 1
      self.attempts.append(attempt)
      return attempt

  return Task(name=name)


def RunSteps(api):

  tasks = [
      create_task(api=api, name='pass'),
      create_task(api=api, name='flake'),
      create_task(api=api, name='fail'),
      create_task(api=api, name='pass_long'),
      create_task(api=api, name='flake_long'),
      create_task(api=api, name='fail_long'),
  ]

  # This is only here to minimize the diff of an expected json file. Happy
  # to remove it in a future CL with less other stuff going on.
  # TODO(mohrr) remove this line.
  tasks.sort(key=lambda x: x.name)

  api.swarming_retry.run_tasks(tasks)
  api.swarming_retry.present_tasks(tasks)

  # Needed for coverage of Task.result.
  _ = tasks[0].result

  api.swarming_retry.raise_failures(tasks)


def GenTests(api):

  # TODO(fxb/35021) Move these helpers to test_api.py.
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

  def collect_data(results, iteration=0):
    return api.override_step_data('launch/collect.%d.collect' % iteration,
                                  api.swarming.collect(results))

  yield (
      api.swarming_retry.test('full_test') +
      collect_data([passed('pass', 0),
                    failed('flake', 0),
                    failed('fail', 0)], iteration=0) +
      collect_data([passed('flake', 1),
                    failed('fail', 0)], iteration=1) +
      collect_data([incomplete('pass_long', 0),
                    incomplete('flake_long', 0),
                    incomplete('fail_long', 0)], iteration=2) +
      collect_data([], iteration=3) +
      collect_data([passed('pass_long', 0)], iteration=4) +
      collect_data([failed('flake_long', 0)], iteration=5) +
      collect_data([failed('fail_long', 0)], iteration=6) +
      collect_data([], iteration=7) +
      collect_data([], iteration=8) +
      collect_data([passed('flake_long', 1)], iteration=9) +
      collect_data([failed('fail_long', 1)], iteration=10))  # yapf: disable
