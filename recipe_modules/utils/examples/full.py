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
  test_memoize(api)
  test_pluralize()


def GenTests(api):
  yield api.status_check.test('basic')
