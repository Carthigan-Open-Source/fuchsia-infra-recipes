# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/swarming_retry',
    'recipe_engine/json',
    'recipe_engine/led',
    'recipe_engine/properties',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

PROPERTIES = {
    'full':
        Property(
            kind=bool,
            default=False,
            help='Whether to run six tasks or just one.',
        ),

    'task_type':
        Property(
            kind=str,
            default='test',
            help='Type of tasks to create. Options: '
            '"test", "internal_failure", "raising", "led", "triggered".',
        ),
}  # yapf: disable


def create_task_class(api):

  class Task(api.swarming_retry.Task):
    """Required subclass for testing swarming_retry.

    Defined inside a function because base class is inside api object.
    """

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
        kwargs['task_ui_link'] = ('https://testhost/task?id=%s' %
                                  kwargs['task_id'])

      attempt = api.swarming_retry.Attempt(**kwargs)
      step = api.step('launch %s' % self.name, None)
      step.presentation.step_summary_text = attempt.task_id

      self._index += 1
      self.attempts.append(attempt)
      return attempt

  return Task


def create_task(api, name):
  Task = create_task_class(api)  # pylint: disable=invalid-name
  return Task(name=name)


def create_internal_failure_task(api, name):
  Task = create_task_class(api)  # pylint: disable=invalid-name

  class InternalFailureTask(Task):

    def process_result(self):
      self.attempts[-1].failure_reason = 'internal failure'

  return InternalFailureTask(name=name)


def create_raising_task(api, name):
  Task = create_task_class(api)  # pylint: disable=invalid-name

  class RaisingTask(Task):

    def process_result(self):
      raise self._api.step.StepFailure('something failed')

  return RaisingTask(name=name)


def create_led_task(api, name):
  return api.swarming_retry.LedTask(
      api=api, name=name, led_data=api.led('get-build', 'builder'))


def create_triggered_task(api, name):
  dimensions = {
      'pool': 'pool',
      'device_type': 'device_type',
  }

  request = api.swarming.task_request().with_name(name)
  request = request.with_slice(0, request[0].with_dimensions(**dimensions))

  return api.swarming_retry.TriggeredTask(api=api, name=name, request=request)


def RunSteps(api, full, task_type):  # pylint: disable=invalid-name

  task_types = {
      'test': create_task,
      'internal_failure': create_internal_failure_task,
      'raising': create_raising_task,
      'led': create_led_task,
      'triggered': create_triggered_task,
  }

  _create_task = task_types[task_type]  # pylint: disable=invalid-name

  if full:
    tasks = [
        _create_task(api=api, name='pass'),
        _create_task(api=api, name='flake'),
        _create_task(api=api, name='fail'),
        _create_task(api=api, name='pass_long'),
        _create_task(api=api, name='flake_long'),
        _create_task(api=api, name='fail_long'),
    ]

  else:
    tasks = [_create_task(api=api, name='task')]

  with api.swarming_retry.retry(tasks) as retry:
    retry.run_tasks()
    retry.present_tasks()

    # Needed for coverage of Task.result.
    _ = tasks[0].result

    # Deliberately not calling retry.raise_failures() here. The __exit__
    # portion of the context will call it for us.


def GenTests(api):  # pylint: disable=invalid-name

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

  yield (
      test_api.test('internal_failure') +
      api.properties(full=False, task_type='internal_failure') +
      test_api.collect_data([test_api.passed_task('task', 0)], iteration=0) +
      test_api.collect_data([test_api.passed_task('task', 1)], iteration=1)
  )  # yapf: disable

  yield (
      test_api.test('raising_process_results') +
      api.properties(full=False, task_type='raising') +
      test_api.collect_data([test_api.passed_task('task', 0)], iteration=0) +
      test_api.collect_data([test_api.passed_task('task', 1)], iteration=1)
  )  # yapf: disable

  yield (
      test_api.test('led_task') +
      api.properties(full=False, task_type='led') +
      api.step_data(
          'launch/collect.0.launch.task.led launch',
          stdout=api.json.output({
              'swarming': {
                  'host_name': 'chromium-swarm.appspot.com',
                  'task_id': '1',
              }}))
  )  # yapf: disable

  yield (
      test_api.test('triggered_task') +
      api.properties(full=False, task_type='triggered')
      #test_api.collect_data([test_api.passed_task('task', 0)], iteration=0) +
      #test_api.collect_data([test_api.passed_task('task', 1)], iteration=1)
  )  # yapf: disable
