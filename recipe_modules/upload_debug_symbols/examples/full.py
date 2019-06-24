# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    'upload_debug_symbols',
    'recipe_engine/path',
]


def RunSteps(api):
  api.upload_debug_symbols(
      step_name='foo',
      gcs_bucket='my-bucket',
      paths=[
          api.path['start_dir'].join('symbols'),
      ])


def GenTests(api):
  yield api.test('basic')
