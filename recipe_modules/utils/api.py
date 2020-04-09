# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Helper functions for common boilerplate tasks.

Top-level functions stored in __init__.py can be imported and used directly
(without needing a `RecipeApi` object) using `RECIPE_MODULES` imports. E.g.:

  ```
  from RECIPE_MODULES.fuchsia.utils import memoize

  @memoize
  def expensive_computation(inputs):
    return do_work(inputs)

  def RunSteps(api, ...):
    expensive_computation(...)
  ```
"""

from recipe_engine import recipe_api


class UtilsApi(recipe_api.RecipeApi):
  pass
