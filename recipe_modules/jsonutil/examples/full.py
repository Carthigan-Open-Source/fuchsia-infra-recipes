# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    'jsonutil',
]


def RunSteps(api):
  commit_msg = """
[foo] Add new foo compatibility tests

This change adds a new test.
"""

  json_field = """
MULTIPLY: `[
  {
    "target": "//src/foo/compat:tests",
    "total_runs": 100
  },
  {
    "target": "//src/foo/host:tests",
    "os": "linux",
    "total_runs": 100
  }
]`
"""

  bad_json_field = """
MULTIPLY: `not a JSON string`
"""

  trailing_comma_json_field = """
MULTIPLY: `[
  {
    "key": "value",
  },
]`
"""

  equals_sign_json_field = """
MULTIPLY = `[
  {
    "key": "value"
  },
]`
"""

  key = 'MULTIPLY'
  api.jsonutil.extract_from_text('extract json', commit_msg + json_field, key,
                                 [])
  api.jsonutil.extract_from_text('extract missing json', commit_msg, key, [])
  api.jsonutil.extract_from_text('extract json permissively',
                                 commit_msg + trailing_comma_json_field, key,
                                 [])
  api.jsonutil.extract_from_text('extract json with equals sign key',
                                 commit_msg + equals_sign_json_field, key, [])
  api.jsonutil.extract_from_text('extract malformatted json',
                                 commit_msg + bad_json_field, key, [])


def GenTests(api):
  yield api.test('extract_json_from_text')
