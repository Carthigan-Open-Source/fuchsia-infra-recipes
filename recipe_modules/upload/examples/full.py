# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia."""

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/upload',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/step',
]

PROPERTIES = {
    'gcs_bucket':
        Property(
            kind=str,
            help='GCS bucket for uploading checkout, build, and test results',
            default=''),
}


def RunSteps(api, gcs_bucket):
  file_path = api.path['cleanup'].join('file-to-upload.txt')
  api.upload.file_to_gcs(source=file_path, bucket=gcs_bucket, subpath='dest')

  dir_path = api.path['cleanup'].join('dir-to-upload')
  api.upload.directory_to_gcs(
      source=dir_path, bucket=gcs_bucket, subpath='dest')


def GenTests(api):
  yield api.test('basic')
