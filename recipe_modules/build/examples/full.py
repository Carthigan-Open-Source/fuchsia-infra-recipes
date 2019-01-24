# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia."""

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/checkout',
    'infra/build',
    'infra/goma',
    'infra/jiri',
    'infra/swarming',
    'infra/testsharder',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
]

PROPERTIES = {
    'has_image': Property(
        kind=bool, help="Whether or not has image.", default=False),
}


def RunSteps(api, has_image):
  target='arm64'
  checkout_root=api.path['start_dir']
  api.build._build_zircon(out_dir=api.path['start_dir'].join('out'),
                          target=target,
                          variants=['host_asan', 'asan'],
                          zircon_args=['FOO=BAR'],
                          jobs=3,
                          checkout_root=checkout_root,)
  build = api.build.FuchsiaBuildResults(
      api=api,
      zircon_build_dir=api.path['start_dir'].join('out', 'zircon'),
      fuchsia_build_dir=api.path['start_dir'].join('out', 'fuchsia'),
      target=target,
      checkout_root=checkout_root,
  )
  build.target
  if has_image:
    build.images['storage-sparse'] =  {
      'path':'packages.tar.gz'
    }
  build.archives['package-archive'] = (
      build.fuchsia_build_dir.join('packages.tar.gz')
  )
  build.upload_results(gcs_bucket='###fuchsia-build###')


def GenTests(api):
  yield (
    api.test('basic') +
    api.buildbucket.try_build(
      project='garnet',
      git_repo="https://fuchsia.googlesource.com/garnet")
  )
  yield (
    api.test('basic_with_image') +
    api.buildbucket.try_build(
      project='garnet',
      git_repo="https://fuchsia.googlesource.com/garnet") +
    api.properties(has_image=True)
  )