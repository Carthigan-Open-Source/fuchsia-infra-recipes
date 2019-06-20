# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia."""

from recipe_engine.config import Enum, List
from recipe_engine.recipe_api import Property

from recipe_engine.recipe_api import Property
from recipe_engine.config import Enum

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
    'recipe_engine/platform',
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
    'export_compdb':
        Property(
            kind=bool,
            help='Whether to export a compdb from GN.',
            default=False),
    'build_generated_sources':
        Property(
            kind=bool,
            help='Whether to build generated sources specifically.',
            default=False),
    'release_version':
        Property(
            kind=str, help='The release version of the checkout.',
            default=None),
}


def RunSteps(api, target, build_type, packages, universe_packages, variants,
             gn_args, ninja_targets, board, product, build_images, gcs_bucket,
             checkout_snapshot, export_compdb, build_generated_sources,
             release_version):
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
      is_from_snapshot=checkout_snapshot,
      release_version=release_version)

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
        collect_build_metrics=upload_results,
        build_images=build_images,
        archives_to_build=archives_to_build,
        gcs_bucket=gcs_bucket,
        export_compdb=export_compdb,
        build_generated_sources=build_generated_sources,
    )

  # Example of extracing BuildArtifacts from build results.
  tester_inputs = build.get_artifacts()
  AssertEqual('fuchsia_build_dir', build.fuchsia_build_dir,
              tester_inputs.fuchsia_build_dir)

  # Example of isolating tester build inputs
  tester_inputs.isolate(api)

  # These statements are just for test coverage, so don't lint them.
  # pylint: disable=pointless-statement
  build.symbolize_tool
  build.llvm_symbolizer
  build.llvm_profdata
  build.llvm_cov
  build.variants
  build.build_type
  # pylint: enable=pointless-statement

  # This might raise a step failure if the size > limit.
  try:
    build.check_filesystem_sizes()
  except api.step.StepFailure:
    pass

  if upload_results:
    build.upload_results(gcs_bucket=gcs_bucket)

  # These statements are just for test coverage, so don't lint them.
  # pylint: disable=pointless-statement
  api.build.variants
  api.build.build_type
  api.build.run_tests
  api.build.environment_tags
  api.build.debug_symbol_bucket
  # pylint: enable=pointless-statement

  # Run the testsharder to collect test specifications and shard them.
  # Always create shards regardless test_in_shards in true or not.
  api.testsharder.execute(
      'create test shards',
      build_dir=build.fuchsia_build_dir,
      tags=[],
  )


def AssertEqual(name, exp, act):
  assert exp == act, "%s: expected %s but got %s" % (name, exp, act)


def GenTests(api):
  # Test cases that run no tests.
  yield api.build.test('default', properties={})

  yield api.build.test('default_cq', tryjob=True)

  # Various property edge cases.
  yield api.build.test('mac', properties={}) + api.platform.name('mac')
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
      'release_with_version',
      properties=dict(
          build_type='release',
          release_version='19700101_00_RC077',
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

  yield api.build.test(
      'exclude_images',
      properties=dict({
          'experimental.builder_tester': True,
          'build.exclude_images': True,
      }),
  )

  filesystem_sizes_too_large = [{
      'name': 'img-name',
      'value': 101,
      'limit': 100,
  }]
  yield (api.build.test(
      'storage_sparse_too_large',
      properties={
          'target': 'x64',  # specified to match out dir
      }) + api.path.exists(api.path['start_dir'].join(
          'out', 'x64', 'filesystem_sizes.json')) + api.step_data(
              'check filesystem sizes.read filesystem sizes',
              api.file.read_json(json_content=filesystem_sizes_too_large),
          ))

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

  # Test case for uploading filesystem sizes to BigQuery
  filesystem_sizes = [{
      'name': 'img-name',
      'value': 1,
      'limit': 1,
  }, {
      'name': 'other-img-name',
      'value': 1,
      'limit': 0,
  }]
  yield api.build.test(
      'upload_filesystem_sizes',
      properties={
          'gcs_bucket': '###fuchsia-build###',
          'target': 'x64',  # specified to match out dir
      },
  ) + api.path.exists(api.path['start_dir'].join(
      'out', 'x64', 'filesystem_sizes.json')) + api.step_data(
          'check filesystem sizes.read filesystem sizes',
          api.file.read_json(json_content=filesystem_sizes),
      )

  # Test case for uploading debug symbols from snapshot
  yield api.build.test(
      'upload_debug_symbols_from_snapshot',
      properties=dict(
          build_type='release',
          target='x64',
          run_tests=True,
          gcs_bucket='###fuchsia-build###',
          checkout_snapshot=True,
      ),
  )

  # Test case for uploading debug symbols from release version
  yield api.build.test(
      'upload_debug_symbols_from_release_version',
      properties=dict(
          build_type='release',
          target='x64',
          run_tests=True,
          gcs_bucket='###fuchsia-build###',
          release_version='20190618_00_RC000',
      ),
  )

  # Test case for skipping blobstats uploading if the blobstats script fails.
  yield api.build.test(
      'blobstats_fails',
      properties=dict(gcs_bucket='###fuchsia-build###',),
  ) + api.step_data(
      'upload build results.blobstats', retcode=255)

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

  # Test case for crash in Clang.
  yield api.build.test(
      'clang_crash_in_zircon',
      properties=dict(
          target='x64',
          gcs_bucket='###fuchsia-build###',
      ),
      create_shards=False,
  ) + api.step_data(
      'build.build fuchsia.ninja.zircon', retcode=1)

  yield api.build.test(
      'clang_crash_in_fuchsia',
      properties=dict(
          target='x64',
          gcs_bucket='###fuchsia-build###',
      ),
      create_shards=False,
  ) + api.step_data(
      'build.build fuchsia.ninja.fuchsia', retcode=1)

  # Test case for compilation database.
  yield api.build.test(
      'compdb',
      properties=dict(export_compdb=True),
  )

  # Test case for building generated sources.
  yield api.build.test(
      'generated_sources',
      properties=dict(build_generated_sources=True),
  )
