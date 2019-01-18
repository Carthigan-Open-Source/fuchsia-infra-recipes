# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import re

DEPS = [
    'release',
]


def RunSteps(api):
  assert api.release.COMMIT_MESSAGE_PREFIX
  assert re.compile(api.release.COMMIT_MESSAGE_PATTERN)
  assert re.compile(api.release.CANDIDATE_NAME_PATTERN)


def GenTests(api):
  yield api.test('basic')
