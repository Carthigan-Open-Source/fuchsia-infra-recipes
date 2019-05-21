# Copyright 2013 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    'infra/artifacts',
    'recipe_engine/path',
    'recipe_engine/buildbucket',
]


def RunSteps(api):
  # Example of storing an output artifact for the current build.
  some_file = api.path['start_dir'].join('path', 'to', 'file')
  api.artifacts.store_bb_build_output(gcs_bucket="bucket", src_path=some_file)

  # Example of storing a collection of test output artifacts for the current build.
  api.artifacts.store_test_outputs(
      gcs_bucket="bucket",
      test_env="Intel NUC",
      test_outputs=[{
          "name": "a_test",
          "output_file": "a_test.stdout-stderr.txt",
      }, {
          "name": "b_test",
          "output_file": "b_test.stdout-stderr.text",
      }])

  # We only call this twice because recipe_engine requires that we have 100% coverage
  # including in ArtifactsApi.__call__ when self.exe is already set.
  api.artifacts.store_test_outputs(
      gcs_bucket="bucket",
      test_env="Intel NUC",
      test_outputs=[{
          "name": "c_test",
          "output_file": "c_test.stdout-stderr.txt",
      }])


def GenTests(api):
  yield api.test('tryjob') + api.m.buildbucket.try_build()
