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
    'recipe_engine/file',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
]

PROPERTIES = {
    'build_for_testing': Property(
        kind=bool, help="Whether or not build for testing.", default=False),
}



def RunSteps(api, build_for_testing):
  target='arm64'
  checkout_root=api.path['start_dir']
  build = api.build.FuchsiaBuildResults(
      api=api,
      zircon_build_dir=api.path['start_dir'].join('out', 'build-zircon', 'build-%s' % target),
      fuchsia_build_dir=api.path['start_dir'].join('out', 'debug-%s' % target),
      target=target,
      checkout_root=checkout_root,
  )
  api.build._build_zircon(out_dir=api.path['start_dir'].join('out'),
                          target=target,
                          variants=['host_asan', 'asan'],
                          zircon_args=['FOO=BAR'],
                          jobs=3,
                          checkout_root=checkout_root,)
  api.build._build_fuchsia(
      build=build,
      build_type='debug',
      packages=['topaz/packages/default'],
      variants=['profile'],
      gn_args=['super_arg=false', 'less_super_arg=true'],
      ninja_targets=['//target:one', '//target:two'],
      board='topaz/boards/x64.gni',
      product='topaz/products/default.gni',
      collect_build_metrics=True,
      build_for_testing=build_for_testing,
      archives_to_build=('archive', 'package-archive', 'symbol-archive', 'breakpad-symbol-archive'),
      jobs=3,
  )

  build.target
  build.archives['package-archive'] = (
      build.fuchsia_build_dir.join('packages.tar.gz')
  )
  build.upload_results(gcs_bucket='###fuchsia-build###')

  build.check_fvm_size()


def GenTests(api):
  yield (
    api.test('basic') +
    api.buildbucket.try_build(
      project='garnet',
      git_repo="https://fuchsia.googlesource.com/garnet")
  )
  yield (
    api.test('basic_with_testing') +
    api.buildbucket.try_build(
      project='garnet',
      git_repo="https://fuchsia.googlesource.com/garnet") +
    api.properties(build_for_testing=True)
  )
