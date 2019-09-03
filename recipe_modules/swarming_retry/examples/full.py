# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/swarming_retry',
    'recipe_engine/json',
    'recipe_engine/properties',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

PROPERTIES = {
  'full': Property(
      kind=bool,
      default=False,
      help="Whether to run six tasks or just one.",
  ),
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


def RunSteps(api, full):

  if full:
    tasks = [
        create_task(api=api, name='pass'),
        create_task(api=api, name='flake'),
        create_task(api=api, name='fail'),
        create_task(api=api, name='pass_long'),
        create_task(api=api, name='flake_long'),
        create_task(api=api, name='fail_long'),
    ]
  else:
    tasks = [create_task(api=api, name='task')]

  api.swarming_retry.run_tasks(tasks)
  api.swarming_retry.present_tasks(tasks)

  # Needed for coverage of Task.result.
  _ = tasks[0].result

  api.swarming_retry.raise_failures(tasks)


def GenTests(api):

  test_api = api.swarming_retry

  yield (
      test_api.test('full_test') +
      api.properties(full=True) +

      test_api.collect_data([
          test_api.passed_task('pass', 0),
          test_api.failed_task('flake', 0),
          test_api.failed_task('fail', 0),
      ], iteration=0) +

      test_api.collect_data([
          test_api.passed_task('flake', 1),
          test_api.failed_task('fail', 0),
      ], iteration=1) +

      test_api.collect_data([
          test_api.incomplete_task('pass_long', 0),
          test_api.incomplete_task('flake_long', 0),
          test_api.incomplete_task('fail_long', 0),
      ], iteration=2) +

      test_api.collect_data([], iteration=3) +

      test_api.collect_data([
          test_api.passed_task('pass_long', 0),
      ], iteration=4) +

      test_api.collect_data([
          test_api.failed_task('flake_long', 0),
      ], iteration=5) +

      test_api.collect_data([
          test_api.failed_task('fail_long', 0),
      ], iteration=6) +

      test_api.collect_data([], iteration=7) +
      test_api.collect_data([], iteration=8) +

      test_api.collect_data([
          test_api.passed_task('flake_long', 1),
      ], iteration=9) +

      test_api.collect_data([
          test_api.failed_task('fail_long', 1),
      ], iteration=10)
  )  # yapf: disable

  yield (
      test_api.test('timeout_then_pass') +
      api.properties(full=False) +
      test_api.collect_data([test_api.timed_out_task('task', 0)], iteration=0) +
      test_api.collect_data([test_api.passed_task('task', 1)], iteration=1)
  )  # yapf: disable
