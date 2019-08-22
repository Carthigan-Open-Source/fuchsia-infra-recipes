# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for uploading build and test outputs."""

DEPS = [
    'infra/testing',
    'infra/upload',
    'recipe_engine/file',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/step',
]

from recipe_engine.recipe_api import Property

PROPERTIES = {
    'upload_to_catapult':
        Property(
            param_name='upload_to_catapult',
            kind=bool,
            help='Whether to upload perf data to catapult',
            default=False),
}


def RunSteps(api, upload_to_catapult):
  gcs_bucket = 'bucket'
  file_path = api.path['cleanup'].join('file-to-upload.txt')
  api.upload.file_to_gcs(source=file_path, bucket=gcs_bucket, subpath='dest')

  dir_path = api.path['cleanup'].join('dir-to-upload')
  api.upload.directory_to_gcs(
      source=dir_path, bucket=gcs_bucket, subpath='dest')

  if upload_to_catapult:
    catapult_dir = api.path.mkdtemp('catapult')
    catapult_file = catapult_dir.join('output.catapult_json')
    api.file.write_json('write_json', catapult_file, {})
    deprecated_catapult_file = catapult_dir.join('deprecated.catapult_json')
    api.file.write_json('write_json', deprecated_catapult_file, {})
    api.upload.test_outputs_to_catapult(catapult_dir)


def GenTests(api):
  yield api.test('basic')
  yield (api.test('upload_to_catapult') +
         api.properties(upload_to_catapult=True))
