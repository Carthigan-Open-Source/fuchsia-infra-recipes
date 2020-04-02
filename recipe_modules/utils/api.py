# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Helper functions for common boilerplate tasks.

Top-level functions can be imported and used directly (without needing a
`RecipeApi` object) using `RECIPE_MODULES` imports. E.g.:

  ```
  from RECIPE_MODULES.fuchsia.utils.api import memoize

  @memoize
  def expensive_computation(inputs):
    return do_work(inputs)

  def RunSteps(api, ...):
    expensive_computation(...)
  ```
"""

import functools

from recipe_engine import recipe_api


def memoize(func):
  """A decorator to cache the return values of a function by args/kwargs."""
  cache = {}

  @functools.wraps(func)
  def wrapper(*args, **kwargs):
    key = (args, frozenset(kwargs.iteritems()))
    if key not in cache:
      cache[key] = func(*args, **kwargs)
    return cache[key]

  return wrapper


class UtilsApi(recipe_api.RecipeApi):
  memoize = staticmethod(memoize)

  def retry(self, func, max_attempts, sleep=5.0, backoff_factor=1.5):
    """Retry the given function with exponentional backoff.

    Args:
      func (function(int) -> bool): A function that performs the action that
        should be retried on failure. It takes no arguments and returns a
        boolean indicating whether the attempt was successful. Raising
        `StepFailure` also indicates a failure that should be retried. Any
        other exception will end the retry loop and bubble up.
      max_attempts (int): How many times to try before giving up.
      sleep (int or float): The time to sleep after the first attempt.
      backoff_factor (int or float): The factor by which the sleep time will
        be multiplied after each attempt.
    """
    for attempt in range(max_attempts):
      try:
        success = func()
      except self.m.step.StepFailure:
        if attempt == max_attempts - 1:
          raise
      else:
        if success:
          break

      self.m.time.sleep(sleep)
      sleep *= backoff_factor
