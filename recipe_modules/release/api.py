# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import re

from recipe_engine import recipe_api


class ReleaseApi(recipe_api.RecipeApi):
  """ReleaseApi supports release automation."""

  COMMIT_MESSAGE_PREFIX = '[release] '
  CANDIDATE_NAME_PATTERN = r'\d{8}_(?P<version>\d{2})_RC\d{2}'
  COMMIT_MESSAGE_PATTERN = '%s(?P<candidate_name>%s)' % (
      re.escape(COMMIT_MESSAGE_PREFIX), CANDIDATE_NAME_PATTERN)

  def __init__(self, *args, **kwargs):
    super(ReleaseApi, self).__init__(*args, **kwargs)
