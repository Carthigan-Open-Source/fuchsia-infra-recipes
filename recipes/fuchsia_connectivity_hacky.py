# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia and running connectivity tests.

TODO(IN-831): This will be replaced when host-target-interaction infra
is in place.

This differs from the fuchsia recipe in the following ways:
* Host-side connectivity tests are run instead of unit tests.
* Tests are always run.
"""

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/fuchsia',
    'infra/testing',
    'recipe_engine/buildbucket',
    'recipe_engine/path',
    'recipe_engine/properties',
]

PROPERTIES = {
    'testbed':
        Property(kind=str, help='The testbed swarming dimension.', default=None),
}


def RunSteps(api, testbed):

  checkout = api.checkout.deprecated_fuchsia_checkout(
      path=api.path['start_dir'],
      build=api.buildbucket.build,
      manifest='garnet/garnet',
      remote='https://fuchsia.googlesource.com/integration',
      project='garnet',
  )

  build = api.build.deprecated_build(
      build_dir=api.path['start_dir'].join('out'),
      checkout=checkout,
      target='x64',
      build_type='debug',
      packages=['garnet/packages/tools/sl4f', 'garnet/packages/garnet'],
      board='boards/x64.gni',
  )

  test_results = api.testing.deprecated_test(
      build=build,
      test_pool='fuchsia.tests.connectivity',
      timeout_secs=60*60,
      pave=True,
      test_cmds=['run fuchsia-pkg://fuchsia.com/sl4f#meta/sl4f.cmx'],
      device_type='Intel NUC Kit NUC6i3SYK',
      symbolize_tool=build.symbolize_tool,
      llvm_symbolizer=build.llvm_symbolizer,
      ids_txt=build.ids,
      extra_dimensions={
          'testbed': testbed,
      },
      host_cmd=['/etc/connectivity/host_cmds.sh'],
  )

  test_results.raise_failures()


def GenTests(api):

  # Test cases for running Fuchsia connectivity tests as a swarming task.
  yield api.fuchsia.test(
      'successful_run',
      properties=dict(
        run_tests=True,
      ),
    )
