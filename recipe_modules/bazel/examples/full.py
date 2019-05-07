# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    'bazel',
    'recipe_engine/path',
]

def RunSteps(api):
  # Ensure that bazel is installed.
  bazel_path = api.bazel.ensure_bazel()
  assert api.path.basename(bazel_path) == 'bazel'

def GenTests(api):
  yield api.test('basic')
