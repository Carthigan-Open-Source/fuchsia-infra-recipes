# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    'fuchsia/utils',
    'fuchsia/status_check',
    'recipe_engine/python',
    'recipe_engine/step',
]

from RECIPE_MODULES.fuchsia.utils import memoize, pluralize


def test_retry(api):
  max_attempts = 2

  call_count = {'count': 0}

  def func_to_retry():
    call_count['count'] += 1
    api.step('step to retry', None)
    # Only the last attempt is successful.
    success = (call_count['count'] == max_attempts)
    return success

  api.utils.retry(func_to_retry, max_attempts)
  assert call_count['count'] == max_attempts

  call_count = {'count': 0}

  def raising_func():
    call_count['count'] += 1
    return api.python.failing_step('failing step to retry', 'should fail')

  try:
    api.utils.retry(raising_func, max_attempts)
  except api.step.StepFailure:
    pass
  else:  # pragma: no cover
    assert False, 'api.utils.retry should raise if the last attempt raises'

  assert call_count['count'] == max_attempts


def test_memoize(api):
  unique_call_count = {'count': 0}

  @memoize
  def sleep(seconds, add_one=False):
    unique_call_count['count'] += 1
    if add_one:
      seconds += 1
    api.step('sleep %d seconds' % seconds, ['sleep', str(seconds)])
    return seconds

  assert sleep(5) == 5
  assert unique_call_count['count'] == 1
  assert sleep(5) == 5
  assert unique_call_count['count'] == 1

  # Cached inputs should be keyed by both args and kwargs.
  assert sleep(5, add_one=True) == 6
  assert unique_call_count['count'] == 2
  assert sleep(5, add_one=True) == 6
  assert unique_call_count['count'] == 2


def test_pluralize():
  assert pluralize('cat', 2) == '2 cats'
  assert pluralize('cat', 1) == '1 cat'
  assert pluralize('cat', 0) == '0 cats'
  assert pluralize('cat', ['Tom']) == '1 cat'
  assert pluralize('mouse', 2, plural='mice') == '2 mice'


def RunSteps(api):
  test_retry(api)
  test_memoize(api)
  test_pluralize()


def GenTests(api):
  yield api.status_check.test('basic')
