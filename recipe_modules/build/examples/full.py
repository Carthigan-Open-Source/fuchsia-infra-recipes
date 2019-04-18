# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia."""

from contextlib import contextmanager

from recipe_engine.config import Enum, List, ReturnSchema, Single
from recipe_engine.recipe_api import Property

import re

from recipe_engine.recipe_api import Property
from recipe_engine.config import ConfigGroup, Single, Enum
from RECIPE_MODULES.infra.build.api import FuchsiaBuildApi

TARGETS = ['arm64', 'x64']

BUILD_TYPES = ['debug', 'release', 'thinlto', 'lto']

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/experimental',
    'infra/fuchsia',
    'infra/testing',
    'infra/testsharder',
    'recipe_engine/cipd',
    'recipe_engine/file',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
]

PROPERTIES = {
    # Properties controlling a Fuchsia build.
    'target':
        Property(kind=Enum(*TARGETS), help='Target to build'),
    'build_type':
        Property(
            kind=Enum(*BUILD_TYPES), help='The build type', default='debug'),
    'packages':
        Property(kind=List(basestring), help='Packages to build', default=[]),
    'universe_packages':
        Property(
            kind=List(basestring),
            help='Packages to build and add to the universe set',
            default=[]),
    'variants':
        Property(
            kind=List(basestring),
            help='--variant arguments to gen.py',
            default=[]),
    'gn_args':
        Property(
            kind=List(basestring), help='Extra args to pass to GN', default=[]),
    'ninja_targets':
        Property(
            kind=List(basestring),
            help='Extra target args to pass to ninja',
            default=[]),
    'board':
        Property(kind=str, help='Board to build', default=None),
    'product':
        Property(kind=str, help='Product to build', default=None),
    'zircon_args':
        Property(
            kind=List(basestring),
            help=
            'Additional args to pass to zircon build using standard FOO=bar syntax.',
            default=[]),
    'build_images':
        Property(
            kind=bool,
            help='Whether to build images needed to boot and test fuchsia.',
            default=False),
    'gcs_bucket':
        Property(
            kind=str,
            help='GCS bucket for uploading checkout, build, and test results',
            default=''),
    'checkout_snapshot':
        Property(
            kind=bool,
            help='Whether the checkout is from snapshot.',
            default=False),
    'run_host_tests':
        Property(kind=bool, help='Whether to run host tests', default=False),
}


def RunSteps(api, target, build_type, packages, universe_packages, variants,
             gn_args, ninja_targets, board, product, zircon_args, build_images,
             gcs_bucket, checkout_snapshot, run_host_tests):
  upload_results = gcs_bucket

  if upload_results:
    archives_to_build = ('archive', 'package-archive', 'symbol-archive',
                         'breakpad-symbol-archive')
  else:
    archives_to_build = ()

  checkout = api.checkout.CheckoutResults(
      api=api,
      root_dir=api.path['start_dir'],
      snapshot_file=api.path['start_dir'].join('snapshot'),
      is_from_snapshot=checkout_snapshot)

  if api.experimental.builder_tester:
    build = api.build(checkout, collect_build_metrics=True)
  else:
    build = api.build.with_options(
        build_dir=api.path['start_dir'].join('out'),
        checkout=checkout,
        target=target,
        build_type=build_type,
        packages=packages,
        universe_packages=universe_packages,
        variants=variants,
        gn_args=gn_args,
        ninja_targets=ninja_targets,
        board=board,
        product=product,
        zircon_args=zircon_args,
        collect_build_metrics=upload_results,
        build_images=build_images,
        archives_to_build=archives_to_build,
    )

  # Example of extracing BuildArtifacts from build results.
  tester_inputs = build.get_artifacts()
  AssertEqual('fuchsia_build_dir', build.fuchsia_build_dir,
              tester_inputs.fuchsia_build_dir)

  # Example of isolating tester build inputs
  tester_inputs.isolate(api)

  host_test_results = None
  if run_host_tests:
    host_test_results = api.build.test_on_host(build)

  build.symbolize_tool
  build.llvm_symbolizer
  build.llvm_profdata
  build.llvm_cov
  build.variants
  build.build_type

  build.storage_sparse

  # This might raise a step failure if the size exceeds the maximum.
  try:
    build.check_storage_sparse_size()
  except api.step.StepFailure:
    pass

  if upload_results:
    build.upload_results(gcs_bucket=gcs_bucket, repo='vendor/foobar')

  if host_test_results:
    # Ensure failed_test_outputs gets filled out when tests fail.
    if host_test_results.summary and host_test_results.failed_test_outputs:
      assert host_test_results.failed_test_outputs['[START_DIR]/hello']
    # Ensure passed_test_outputs gets filled out when tests pass.
    if host_test_results.summary and host_test_results.passed_test_outputs:
      assert host_test_results.passed_test_outputs['[START_DIR]/hello']
    host_test_results.raise_failures()

  api.build.variants
  api.build.build_type
  api.build.run_host_tests
  api.build.run_tests
  api.build.environment_tags

  # Run the testsharder to collect test specifications and shard them.
  # Always create shards regardless test_in_shards in true or not.
  shards = api.testsharder.execute(
      'create test shards',
      build_dir=build.fuchsia_build_dir,
      tags=[],
  )

def AssertEqual(name, exp, act):
  assert exp == act, "%s: expected %s but got %s" % (name, exp, act)


def GenTests(api):
  # Test cases that run no tests.
  yield api.build.test('default', properties={})

  # Various property edge cases.
  yield api.build.test(
      'goma_local_cache',
      properties=dict(goma_local_cache=True),
  )
  yield api.build.test(
      'release',
      properties=dict(
          build_type='release',
          checkout_snapshot=True,
          product='topaz/products/default.gni',
          board='topaz/boards/x64.gni',
      ),
  )
  yield api.build.test(
      'lto',
      properties=dict(build_type='lto'),
  )
  yield api.build.test(
      'thinlto',
      properties=dict(build_type='thinlto'),
  )
  yield api.build.test(
      'host_asan',
      properties=dict(variants=['host_asan']),
  )
  yield api.build.test(
      'asan',
      properties=dict(
          target='arm64',
          variants=['host_asan', 'asan'],
          build_images=True,
          gcs_bucket='###fuchsia-build###',
      ),
  )
  yield api.build.test(
      'zircon_args',
      properties=dict(zircon_args=['FOO=BAR']),
  )
  yield api.build.test(
      'gn_args',
      properties=dict(gn_args=['super_arg=false', 'less_super_arg=true']),
  )
  yield api.build.test(
      'ninja_targets',
      properties=dict(ninja_targets=['//target:one', '//target:two']),
  )
  yield api.build.test(
      'board',
      properties=dict(board='topaz/boards/x64.gni'),
  )
  yield api.build.test(
      'board_with_packages',
      properties=dict(
          board='topaz/boards/x64.gni',
          packages=['//topaz/packages:default'],
          gcs_bucket='###fuchsia-build###',
      ),
  )
  yield api.build.test(
      'board_with_packages_builder_tester_api',
      properties=dict({
          'experimental.builder_tester': True,
          'build.board': 'topaz/boards/x64.gni',
          'build.packages': ['//topaz/packages:default'],
          'build.include_breakpad_symbols': True,
          'build.include_symbol_archive': True,
          'gcs_bucket': '###fuchsia-build###',
      }),
  )

  yield (api.build.test(
      'storage_sparse_too_large',
      properties={
        'experimental.builder_tester': True,
      }) +
      api.step_data(
        'check storage-sparse size.fvm.sparse.blk size',
        api.raw_io.stream_output('101'),
      ) +
      api.step_data(
        'check storage-sparse size.read max size',
        api.file.read_text('100'),
      )
  )

  yield api.build.test(
      'product',
      properties=dict(product='topaz/products/default.gni'),
  )
  yield api.build.test(
      'product_with_universe_packages',
      properties=dict(
          product='topaz/products/default.gni',
          universe_packages=['//topaz/packages:default'],
      ),
  )

  # Test case for generating build traces and bloaty analysis
  yield api.build.test(
      'upload_build_metrics',
      properties=dict(
          build_type='release',
          target='x64',
          run_tests=True,
          gcs_bucket='###fuchsia-build###',
      ),
  ) + api.path.exists(api.path['start_dir'].join('out', 'x64', 'obj', 'build',
                                                 'images', 'system.snapshot'))

  # Test case for uploading debug symbols
  yield api.build.test(
      'upload_debug_symbols',
      properties=dict(
          build_type='release',
          target='x64',
          run_tests=True,
          gcs_bucket='###fuchsia-build###',
      ),
  ) + api.path.exists(api.path['start_dir'].join('out', 'x64', 'ids.txt'))

  # Test case for custom Clang toolchain.
  yield api.build.test(
      'clang_toolchain_from_cipd',
      properties={
          'target': 'x64',
          'build.clang_toolchain': {
              'type': 'cipd',
              'instance': api.cipd.make_resolved_version(None),
          },
      },
  )
  yield api.build.test(
      'clang_toolchain_from_isolate',
      properties={
          'target': 'x64',
          'build.clang_toolchain': {
              'type': 'isolated',
              'instance': 'abc123',
          },
      },
  )

  yield api.fuchsia.test(
      'host_tests_failure',
      expect_failure=True,  # Failure step injected below.
      properties=dict(run_host_tests=True),
      steps=[api.fuchsia.test_step_data(failure=True, host_results=True)])
  yield api.fuchsia.test(
      'host_tests',
      properties=dict(run_host_tests=True),
  ) + api.build.test('default')
  yield api.fuchsia.test(
      'host_tests_ninja_target',
      properties=dict(run_host_tests=True,
                      ninja_targets=[FuchsiaBuildApi.HOST_TESTS_NINJA_TARGET]),
  ) + api.build.test('default')
  host_targets = ['host_x64/a', 'host_x64/b']
  yield api.fuchsia.test(
      'host_tests_no_ninja_targets',
      properties={
        'experimental.builder_tester': True,
        'build.run_host_tests':True
      },
      steps=[
          api.fuchsia.step_data(
              'build.build fuchsia.ls host executables',
              stdout=api.raw_io.output_text('\n'.join(host_targets)))
          ]
  ) + api.build.test('default')
