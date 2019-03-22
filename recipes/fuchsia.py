# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia and running tests."""

import os
import re

from recipe_engine.config import Enum, List, Set, Single
from recipe_engine.recipe_api import Property

TARGETS = ['arm64', 'x64']

BUILD_TYPES = ['debug', 'release', 'thinlto', 'lto']

#TODO Make this constant importable for fuchsia.py and fuchsia_new.py
BUILD_ARTIFACT_HASH_PROPERTY = 'build_artifact_hash'

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/experimental',
    'infra/fuchsia',
    'infra/git',
    'infra/gsutil',
    'infra/hash',
    'infra/jiri',
    'infra/release',
    'infra/tar',
    'infra/testsharder',
    'infra/testing',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/context',
    'recipe_engine/file',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/platform',
    'recipe_engine/properties',
    'recipe_engine/python',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

PROPERTIES = {
    # -----------------------CHECKOUT-related properties------------------------
    # NOTE: These properties are ignored if checkout_snapshot is True.
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use', default=None),
    'remote':
        Property(kind=str, help='Remote manifest repository', default=None),
    'repo':
        Property(
            kind=str, help='Repo to checkout, build, and test', default=None),
    'checkout_snapshot':
        Property(
            kind=bool,
            help='Whether or not to checkout from a Jiri snapshot.'
            ' Snapshot is expected to be found at revision in repository.',
            default=False),

    # --------------------------BUILD-related properties------------------------
    'target':
        Property(kind=Enum(*TARGETS), help='Target to build', default='arm64'),
    'build_type':
        Property(
            kind=Enum(*BUILD_TYPES), help='The build type', default='debug'),
    'packages':
        Property(kind=List(basestring), help='Packages to build', default=[]),
    'variants':
        Property(
            kind=List(basestring),
            help='--variant arguments to GN in `select_variant`',
            default=[]),
    'gn_args':
        Property(
            kind=List(basestring), help='Extra args to pass to GN', default=[]),
    'ninja_targets':
        Property(
            kind=Set(basestring),
            help='A set of extra target args to pass to ninja',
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
    'include_breakpad_symbols':
        Property(
            kind=bool,
            help='Whether to build and upload breakpad_symbols',
            default=False),
    'include_symbol_archive':
        Property(
            kind=bool,
            help=
            'Whether to build and upload a tar archive of all symbolized binaries',
            default=False),

    # ---------------------------TEST-related properties------------------------
    'test_in_shards':
        Property(
            kind=bool, help='Whether to run tests as shards', default=False),
    'run_tests':
        Property(kind=bool, help='Whether to run target tests', default=False),
    'runtests_args':
        Property(
            kind=str,
            help='Shell-quoted string to add to the runtests commandline',
            default=''),
    'run_host_tests':
        Property(kind=bool, help='Whether to run host tests', default=False),
    'test_pool':
        Property(
            kind=str,
            help='Swarming pool from which a test task will be drawn',
            default='fuchsia.tests'),
    'environment_tags':
        Property(
            kind=List(str),
            help='Tags of environments on which the testsharder will key',
            default=[]),
    'device_type':
        Property(
            kind=str,
            help='The type of device to execute tests on, if the value is'
            ' not QEMU it will be passed to Swarming as the device_type'
            ' dimension',
            default='QEMU'),
    'networking_for_tests':
        Property(
            kind=bool,
            help='Whether tests should have access to the network',
            default=True),
    'pave':
        Property(
            kind=bool,
            help='Whether to pave images the device for testing. (Ignored if'
            ' device_type == QEMU)',
            default=True),
    'test_timeout_secs':
        Property(
            kind=Single((int, float)),
            help='How long to wait until timing out on tests',
            default=40 * 60),
    'requires_secrets':
        Property(
            kind=bool,
            help='Whether any plaintext needs to be supplied to the tests',
            default=False),

    # ---------------------------UPLOAD-related properties----------------------
    'gcs_bucket':
        Property(
            kind=str,
            help='GCS bucket for uploading checkout, build, and test results',
            default=''),
    'parent_id':
        Property(
            kind=long,
            help='Parent build\'s buildbucket id',
            default=0),
}


def RunSteps(api, project, manifest, remote, repo, checkout_snapshot, target,
             build_type, packages, variants, gn_args, ninja_targets, board,
             product, zircon_args, include_breakpad_symbols,
             include_symbol_archive, test_in_shards, run_tests, runtests_args,
             run_host_tests, test_pool, environment_tags, device_type,
             networking_for_tests, pave, test_timeout_secs, requires_secrets,
             gcs_bucket, parent_id):
  if api.experimental.builder_tester:
    BuildAndTriggerTester(api, repo, gcs_bucket, run_host_tests,
                          environment_tags, parent_id)
  else:
    BuildAndTest(api, project, manifest, remote, repo, checkout_snapshot,
                 target, build_type, packages, variants, gn_args, ninja_targets,
                 board, product, zircon_args, include_breakpad_symbols,
                 include_symbol_archive, test_in_shards, run_tests,
                 runtests_args, run_host_tests, test_pool, environment_tags,
                 device_type, networking_for_tests, pave, test_timeout_secs,
                 requires_secrets, gcs_bucket)


def BuildAndTriggerTester(api, repo, gcs_bucket, run_host_tests,
                          environment_tags, parent_id):
  tryjob = api.properties.get('tryjob')
  upload_results = not tryjob and gcs_bucket

  # Handle illegal settings around secrets.
  if api.testing.requires_secrets:
    if tryjob or api.testing.device_type != 'QEMU':
      raise api.step.InfraFailure(
          'the secrets pipeline is only supported in CI and on QEMU')

  checkout = api.checkout()

  if upload_results:
    checkout.upload_results(gcs_bucket, parent_id)

  with api.step.nest('validate checkout'):
    with api.step.nest('ensure json validator'):
      with api.context(infra_steps=True):
        cipd_dir = api.path['start_dir'].join('cipd', 'json_validator')
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package('fuchsia/tools/json_validator/${platform}', 'latest')
        api.cipd.ensure(cipd_dir, pkgs)

    validator = cipd_dir.join('json_validator')

    if repo:
      # Garnet & Peridot merged into the Fuchsia stem, this logic represents
      # their current state pending further unification inside a single repo.
      if repo == 'fuchsia':
        layers = ['garnet', 'peridot']
      else:
        layers = [repo]
      for layer in layers:
        if layer.startswith('vendor/'):
          vendor = layer[len('vendor/'):]
          layer_args = [
              '--vendor-layer',
              vendor,
          ]
          namespace_args = [
              '--namespaces',
              vendor,
          ]
        else:
          layer_args = [
              '--layer',
              layer,
          ]
          namespace_args = []

        api.python(
            'validate %s FIDL namespaces' % layer,
            api.path['start_dir'].join('scripts', 'style',
                                       'verify-fidl-libraries.py'),
            args=layer_args + namespace_args)

        api.python(
            'validate %s build packages' % layer,
            api.path['start_dir'].join('scripts', 'packages',
                                       'verify_layer.py'),
            args=layer_args + [
                '--json-validator',
                validator,
            ])

  collect_build_metrics = upload_results
  # If we are only running host-side tests then we do not need the full
  # set of images used to boot and test fuchsia.
  build_images = (not run_host_tests or run_tests)

  build = api.build(checkout, collect_build_metrics, build_images)

  if api.build.run_host_tests:
    host_test_results = api.build.test_on_host(build)
    host_test_results.raise_failures()

  if upload_results:
    build.upload_results(gcs_bucket=gcs_bucket, repo=repo, build_id=parent_id)

  shards = None
  if api.testing.tests_in_shards:
    # Run the testsharder to collect test specifications and shard them.
    shards = api.testsharder.execute(
        'create test shards',
        build_dir=build.fuchsia_build_dir,
        tags=environment_tags,
    )

  build_artifacts = build.get_artifacts(shards)
  if api.build.run_tests:
    build_artifact_hash = build_artifacts.isolate(api)
    step_result = api.step('logging build_artifact_hash', cmd=None)
    step_result.presentation.properties[BUILD_ARTIFACT_HASH_PROPERTY] = build_artifact_hash

  # If run_tests is true, then tests are included in the image, and we only care
  # about the size of the production image without tests.
  if build_artifacts.build_type == 'release' and not (
      api.build.run_tests or api.build.run_host_tests):
    with api.step.nest('check storage-sparse size'):
      size = build.storage_sparse.required_size
      max_size = build.max_storage_sparse_size
      if max_size > 0:
        assert size <= max_size, \
          'storage-sparse too large; was %d, but must be less than %d' % (size, max_size)


def BuildAndTest(api, project, manifest, remote, repo, checkout_snapshot,
                 target, build_type, packages, variants, gn_args, ninja_targets,
                 board, product, zircon_args, include_breakpad_symbols,
                 include_symbol_archive, test_in_shards, run_tests,
                 runtests_args, run_host_tests, test_pool, environment_tags,
                 device_type, networking_for_tests, pave, test_timeout_secs,
                 requires_secrets, gcs_bucket):
  tryjob = api.properties.get('tryjob')
  upload_results = not tryjob and gcs_bucket

  # Handle illegal settings around secrets.
  if requires_secrets:
    if tryjob or device_type != 'QEMU':
      raise api.step.InfraFailure(
          'the secrets pipeline is only supported in CI and on QEMU')

  buildbucket_build = api.buildbucket.build
  if checkout_snapshot:
    if api.properties.get('tryjob'):
      assert len(buildbucket_build.input.gerrit_changes) == 1
      checkout = api.checkout.from_patchset_snapshot(
          path=api.path['start_dir'],
          gerrit_change=buildbucket_build.input.gerrit_changes[0])
    else:
      checkout = api.checkout.from_commit_snapshot(
          path=api.path['start_dir'],
          gitiles_commit=buildbucket_build.input.gitiles_commit)

  else:
    assert manifest
    assert remote
    checkout = api.checkout.fuchsia_with_options(
        path=api.path['start_dir'],
        build=buildbucket_build,
        manifest=manifest,
        remote=remote,
        project=project,
    )

  if upload_results:
    checkout.upload_results(gcs_bucket)

  with api.step.nest('validate checkout'):
    with api.step.nest('ensure json validator'):
      with api.context(infra_steps=True):
        cipd_dir = api.path['start_dir'].join('cipd', 'json_validator')
        pkgs = api.cipd.EnsureFile()
        pkgs.add_package('fuchsia/tools/json_validator/${platform}', 'latest')
        api.cipd.ensure(cipd_dir, pkgs)

    validator = cipd_dir.join('json_validator')

    if repo:
      # Garnet & Peridot merged into the Fuchsia stem, this logic represents
      # their current state pending further unification inside a single repo.
      if repo == 'fuchsia':
        layers = ['garnet', 'peridot']
      else:
        layers = [repo]
      for layer in layers:
        if layer.startswith('vendor/'):
          vendor = layer[len('vendor/'):]
          layer_args = [
              '--vendor-layer',
              vendor,
          ]
          namespace_args = [
              '--namespaces',
              vendor,
          ]
        else:
          layer_args = [
              '--layer',
              layer,
          ]
          namespace_args = []

        api.python(
            'validate %s FIDL namespaces' % layer,
            api.path['start_dir'].join('scripts', 'style',
                                       'verify-fidl-libraries.py'),
            args=layer_args + namespace_args)

        api.python(
            'validate %s build packages' % layer,
            api.path['start_dir'].join('scripts', 'packages',
                                       'verify_layer.py'),
            args=layer_args + [
                '--json-validator',
                validator,
            ])

  collect_build_metrics = upload_results
  # If we are only running host-side tests then we do not need the full
  # set of images used to boot and test fuchsia.
  build_images = (not run_host_tests or run_tests)

  archives_to_build = []
  # If we are not building images, then we need not build package-related
  # targets.
  if build_images:
    archives_to_build.extend(['archive', 'package-archive'])
  if include_breakpad_symbols:
    archives_to_build.append('breakpad-symbol-archive')
  if include_symbol_archive:
    archives_to_build.append('symbol-archive')

  build_dir = api.path['start_dir'].join('out')

  # This tells the build module to calculate the ninja targets itself.
  # See INTK-910 for context.
  # TODO(IN-825): Delete this code path.
  if run_host_tests:
    ninja_targets = (api.build.HOST_TESTS_NINJA_TARGET,)

  build = api.build.with_options(
      build_dir=build_dir,
      checkout=checkout,
      target=target,
      build_type=build_type,
      packages=packages,
      variants=variants,
      gn_args=gn_args,
      ninja_targets=list(ninja_targets),
      board=board,
      product=product,
      zircon_args=zircon_args,
      collect_build_metrics=collect_build_metrics,
      build_images=build_images,
      archives_to_build=tuple(archives_to_build),
  )

  if run_host_tests:
    host_test_results = api.build.test_on_host(build)
    host_test_results.raise_failures()

  if upload_results:
    build.upload_results(gcs_bucket=gcs_bucket, repo=repo)

  shards = None

  if test_in_shards:
    # Run the testsharder to collect test specifications and shard them.
    shards = api.testsharder.execute(
        'create test shards',
        build_dir=build.fuchsia_build_dir,
        tags=environment_tags,
    )

  build_artifacts = build.get_artifacts(shards)

  # Run all the tests
  all_results = []

  if run_tests:
    test_timeout_secs = int(test_timeout_secs)
    if test_in_shards:
      all_results = api.testing.test_in_shards(
          pool=test_pool,
          build_artifacts=build_artifacts,
          shards=build_artifacts.shards,
          timeout_secs=test_timeout_secs)
    else:
      all_results = [
          api.testing.deprecated_test(
              build_artifacts=build_artifacts,
              pool=test_pool,
              timeout_secs=test_timeout_secs,
              pave=pave,
              test_cmds=[
                  'runtests -o %s %s' % (
                      api.testing.results_dir_on_target,
                      runtests_args,
                  ),
              ],
              device_type=device_type,
              external_network=networking_for_tests,
              requires_secrets=requires_secrets,
          )
      ]

  if upload_results:
    for test_results in all_results:
      test_results.upload_results(
          gcs_bucket=gcs_bucket,
          process_coverage_data='profile' in build_artifacts.variants,
          llvm_profdata=build_artifacts.llvm_profdata,
          llvm_cov=build_artifacts.llvm_cov,
          ids_txt=build_artifacts.ids,
      )

  # Raise test failures
  with api.step.defer_results():
    for test_results in all_results:
      test_results.raise_failures()

  # If run_tests is true, then tests are included in the image, and we only care
  # about the size of the production image without tests.
  if build_artifacts.build_type == 'release' and not (
      api.build.run_tests or run_host_tests):
    with api.step.nest('check storage-sparse size'):
      size = build.storage_sparse.required_size
      max_size = build.max_storage_sparse_size
      if max_size > 0:
        assert size <= max_size, \
          'storage-sparse too large; was %d, but must be less than %d' % (size, max_size)


def GenTests(api):
  # Tests using the defaults provided by fuchsia.test().
  yield api.fuchsia.test('default', properties={})
  yield api.fuchsia.test('cq', tryjob=True, properties={})

  # Test cases for running tests.
  yield api.fuchsia.test('isolated_tests', properties=dict(run_tests=True))
  yield api.fuchsia.test(
      'device_tests',
      properties=dict(
          run_tests=True,
          device_type='Intel NUC Kit NUC7i5DNHE',
      ))
  yield api.fuchsia.test(
      'host_tests',
      properties=dict(
          ninja_targets=['build/gn:host_tests'],
          run_host_tests=True,
      ))
  host_targets = ['host_x64/a', 'host_x64/b']
  yield api.fuchsia.test(
      'host_tests_no_ninja_targets',
      properties=dict(run_host_tests=True),
      steps=[
          api.fuchsia.step_data(
              'build.build fuchsia.ls host executables',
              stdout=api.raw_io.output_text('\n'.join(host_targets)))
          ]
  )
  yield api.fuchsia.test(
      'host_and_device_tests',
      properties=dict(
          run_tests=True,
          device_type='Intel NUC Kit NUC7i5DNHE',
          run_host_tests=True,
      ))

  # Test cases for tests with networking.
  yield api.fuchsia.test(
      'isolated_tests_with_networking',
      properties=dict(
          run_tests=True,
          networking_for_tests=True,
      ))

  # Test cases for checking out Fuchsia from a snapshot.
  yield api.fuchsia.test(
      'checkout_from_snapshot',
      clear_default_properties=True,
      properties=dict(
          checkout_snapshot=True,
          repository='https://fuchsia.googlesource.com/snapshots',
          revision='69acf9677ff075e15329cc860d968c1f70be5e6a',
          target='x64',
          packages=['//topaz/packages:default'],
      ),
  )
  yield api.fuchsia.test(
      'cq_checkout_from_snapshot',
      clear_default_properties=True,
      tryjob=True,
      properties=dict(
          checkout_snapshot=True,
          target='x64',
          packages=['//topaz/packages:default'],
      ),
  )
  yield api.fuchsia.test(
      'checkout_snapshot_new_builder_tester_api',
      clear_default_properties=True,
      properties={
          'experimental.builder_tester': True,
          'checkout.use_snapshot': True,
          'checkout.project': 'snapshots',
          'build.target': 'x64',
          'build.packages': ['//topaz/packages:default'],
          'gcs_bucket': '###fuchsia-build###',
          'build.build_type': 'release',
      },
  )
  yield api.fuchsia.test(
      'run_host_test_new_builder_tester_api',
      clear_default_properties=True,
      properties={
          'experimental.builder_tester': True,
          'checkout.use_snapshot': True,
          'checkout.project': 'snapshots',
          'build.target': 'x64',
          'build.packages': ['//topaz/packages:default'],
          'gcs_bucket': '###fuchsia-build###',
          'build.build_type': 'release',
          'build.run_host_tests': True,
      }
  )

  yield api.fuchsia.test(
      'cq_requires_secrets_new_builder_tester_api',
      tryjob=True,
      # Secrets are not supported for tryjobs.
      expect_failure=True,
      clear_default_steps=True,
      properties={
          'checkout.use_snapshot': True,
          'experimental.builder_tester': True,
          'test.requires_secrets': True,
          'test.networking_for_tests': True,
          'build.run_tests': True,
          'test.device_type': 'QEMU',
      },
  )
  yield api.fuchsia.test(
      'ci_requires_secrets_on_hardware_new_builder_tester_api',
      tryjob=False,
      # Secrets are not supported on hardware.
      expect_failure=True,
      clear_default_steps=True,
      properties={
          'checkout.use_snapshot': True,
          'experimental.builder_tester': True,
          'test.requires_secrets': True,
          'test.networking_for_tests': True,
          'build.run_tests': True,
          'test.device_type': 'Intel NUC Kit NUC7i5DNHE',
      },
  )

  # Test the 'vendor/x' case of verifying build packages.
  # The non-vendor case is tested by most other tests.
  yield api.fuchsia.test(
      'build-packages-vendor',
      properties=dict(repo='vendor/foobar'),
  )

  # Test the 'vendor/x' case of verifying build packages.
  # The non-vendor case is tested by most other tests.
  yield api.fuchsia.test(
      'build-packages-vendor_new_builder_tester_api',
      properties={
          'checkout.use_snapshot': True,
          'repo': 'vendor/foobar',
          'experimental.builder_tester': True,
      },
  )

  # Test cases for generating symbol files as part of the build
  yield api.fuchsia.test(
      'include_breakpad_symbols',
      properties=dict(
          # build_type and target determine the path used in the key of
          # fuchsia.breakpad_symbol_summary below.
          build_type='release',
          target='x64',
          ninja_targets=['build/gn:breakpad_symbols'],
          include_breakpad_symbols=True,
      ),
  )
  yield api.fuchsia.test(
      'include_symbol_archive',
      properties=dict(
          build_type='release',
          target='x64',
          include_symbol_archive=True,
      ),
  )

  # Test cases for exercising the secrets pipeline.
  yield api.fuchsia.test(
      'ci_requires_secrets',
      tryjob=False,
      properties=dict(
          requires_secrets=True,
          networking_for_tests=True,
          run_tests=True,
          device_type='QEMU',
      ),
  )
  yield api.fuchsia.test(
      'cq_requires_secrets',
      tryjob=True,
      # Secrets are not supported for tryjobs.
      expect_failure=True,
      clear_default_steps=True,
      properties=dict(
          requires_secrets=True,
          networking_for_tests=True,
          run_tests=True,
          device_type='QEMU',
      ),
  )
  yield api.fuchsia.test(
      'ci_requires_secrets_on_hardware',
      tryjob=False,
      # Secrets are not supported on hardware.
      expect_failure=True,
      clear_default_steps=True,
      properties=dict(
          requires_secrets=True,
          networking_for_tests=True,
          run_tests=True,
          device_type='Intel NUC Kit NUC7i5DNHE',
      ),
  )

  # Test cases for testing in shards.
  # TODO(IN-984): during mass clean-up, move this into into api.testing.test_api.
  testrunner_outputs = [
      'out.tar',
      'testrunner-stdout.txt',
      'testrunner-stderr.txt',
  ]
  yield api.fuchsia.test(
      'test_in_shards',
      clear_default_steps=True,
      properties=dict(
          run_tests=True,
          test_in_shards=True,
      ),
      steps=[
          api.fuchsia.shards_step_data(
              shards=[
                  api.testsharder.shard(
                      name='QEMU',
                      tests=[
                          api.testsharder.test(
                              name='test0',
                              path='/path/to/test0',
                              os='fuchsia',
                          )
                      ],
                      dimensions=dict(device_type='QEMU'),
                  ),
                  api.testsharder.shard(
                      name='NUC',
                      tests=[
                          api.testsharder.test(
                              name='test1',
                              path='/path/to/test1',
                              os='linux',
                          )
                      ],
                      dimensions=dict(device_type='NUC'),
                  ),
              ],
              load_back=False),
          api.testing.tasks_step_data(
              api.swarming.task_result(
                  id='610',
                  name='QEMU',
                  outputs=testrunner_outputs,
              ),
              api.swarming.task_result(
                  id='710',
                  name='NUC',
                  outputs=testrunner_outputs,
              ),
          ),
          api.fuchsia.test_step_data(shard_name='QEMU'),
          api.fuchsia.test_step_data(shard_name='NUC'),
      ])
  yield api.fuchsia.test(
      'test_in_shards_new_builder_tester_api',
      clear_default_steps=True,
      properties={
          'checkout.use_snapshot': True,
          'experimental.builder_tester': True,
          'build.run_tests': True,
          'test.test_in_shards': True,
      },
      steps=[
          api.fuchsia.shards_step_data(shards=[
              api.testsharder.shard(
                  name='QEMU',
                  tests=[
                      api.testsharder.test(
                          name='test0',
                          path='/path/to/test0',
                          os='fuchsia',
                      )
                  ],
                  dimensions=dict(device_type='QEMU'),
              ),
              api.testsharder.shard(
                  name='NUC',
                  tests=[
                      api.testsharder.test(
                          name='test1',
                          path='/path/to/test1',
                          os='linux',
                      )
                  ],
                  dimensions=dict(device_type='NUC'),
              ),
          ], load_back=False),
      ])
