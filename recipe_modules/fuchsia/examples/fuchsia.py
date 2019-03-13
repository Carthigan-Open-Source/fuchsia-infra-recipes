# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Fuchsia and running tests."""

from contextlib import contextmanager

from recipe_engine.config import Enum, List, ReturnSchema, Single
from recipe_engine.recipe_api import Property

import re

TARGETS = ['arm64', 'x64']

BUILD_TYPES = ['debug', 'release', 'thinlto', 'lto']

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/experimental',
    'infra/fuchsia',
    'infra/goma',
    'infra/jiri',
    'infra/testing',
    'infra/testsharder',
    'recipe_engine/buildbucket',
    'recipe_engine/cipd',
    'recipe_engine/file',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

PROPERTIES = {
    # Properties for checking out from a jiri manifest.
    'project':
        Property(kind=str, help='Jiri remote manifest project', default=None),
    'manifest':
        Property(kind=str, help='Jiri manifest to use', default=None),
    'remote':
        Property(kind=str, help='Remote manifest repository', default=None),

    # Properties for checking out from a jiri snapshot.
    'checkout_snapshot':
        Property(
            kind=bool,
            help='Whether to checkout from a snapshot',
            default=False),

    # Properties controlling a Fuchsia build.
    'target':
        Property(kind=Enum(*TARGETS), help='Target to build'),
    'build_type':
        Property(
            kind=Enum(*BUILD_TYPES), help='The build type', default='debug'),
    'packages':
        Property(kind=List(basestring), help='Packages to build', default=[]),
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

    # Properties related to testing Fuchsia.
    'run_tests':
        Property(kind=bool, help='Whether to run tests or not', default=False),
    'runtests_args':
        Property(
            kind=str,
            help='Arguments to pass to the executable running tests',
            default=''),
    'host_cmd':
        Property(
            kind=List(basestring),
            help='Command to run on host after paving',
            default=[]),
    'device_type':
        Property(
            kind=str, help='The type of device to run tests on',
            default='QEMU'),
    'run_host_tests':
        Property(kind=bool, help='Whether to run host tests', default=False),
    'networking_for_tests':
        Property(
            kind=bool,
            help='Whether tests should have access to the network'
            ' (always False if tryjob is True or if device_type'
            ' != QEMU)',
            default=False),
    'requires_secrets':
        Property(
            kind=bool,
            help='Whether any plaintext needs to be supplied to the tests',
            default=False),
    'pave':
        Property(
            kind=bool,
            help='Whether to pave the primary (default) disk on the device.'
            ' Has no meaning if device_type == "QEMU".',
            default=True),
    'test_in_shards':
        Property(
            kind=bool, help='Whether to run tests in shards', default=False),
    'gcs_bucket':
        Property(
            kind=str,
            help='GCS bucket for uploading checkout, build, and test results',
            default=''),
}


def RunSteps(api, project, manifest, remote, checkout_snapshot, target,
             build_type, packages, variants, gn_args, ninja_targets, run_tests,
             runtests_args, device_type, run_host_tests, networking_for_tests,
             requires_secrets, pave, board, product, zircon_args,
             test_in_shards, gcs_bucket, host_cmd):
  upload_results = not api.properties.get('tryjob') and gcs_bucket
  build = api.buildbucket.build

  if checkout_snapshot:
    if api.properties.get('tryjob'):
      assert len(build.input.gerrit_changes) == 1
      checkout = api.checkout.from_patchset_snapshot(
          path=api.path['start_dir'],
          gerrit_change=build.input.gerrit_changes[0])
    else:
      checkout = api.checkout.from_commit_snapshot(
          path=api.path['start_dir'], gitiles_commit=build.input.gitiles_commit)
  else:
    checkout = api.checkout.deprecated_fuchsia_checkout(
        path=api.path['start_dir'],
        build=build,
        manifest=manifest,
        remote=remote,
        project=project,
    )

  # Upload checkout results (i.e., the jiri snapshot) if not a tryjob.
  if upload_results:
    checkout.upload_results(gcs_bucket)

  assert checkout.root_dir
  assert checkout.snapshot_file

  if upload_results:
    archives_to_build = ('archive', 'package-archive', 'symbol-archive',
                         'breakpad-symbol-archive')
  else:
    archives_to_build = ()
  build = api.build.deprecated_build(
      build_dir=api.path['start_dir'].join('out'),
      checkout=checkout,
      target=target,
      build_type=build_type,
      packages=packages,
      variants=variants,
      gn_args=gn_args,
      ninja_targets=ninja_targets,
      board=board,
      product=product,
      zircon_args=zircon_args,
      collect_build_metrics=upload_results,
      build_images=run_tests or test_in_shards,
      archives_to_build=archives_to_build,
  )

  if upload_results:
    build.upload_results(gcs_bucket=gcs_bucket, repo='vender/foobar')

  shards = None
  if test_in_shards or api.testing.tests_in_shards:
    # Run the testsharder to collect test specifications and shard them.
    shards = api.testsharder.execute(
        'create test shards',
        build_dir=build.fuchsia_build_dir,
        label='my_label',
    )

  build_artifacts = build.get_artifacts(shards)
  if api.experimental.builder_tester:
    # TODO(IN-1006): Split the recipe into build.py and test.py at this point.
    if run_tests:
      hash = build_artifacts.isolate(api)
      build_artifacts = api.testing.BuildArtifacts.download(api, hash)

  if run_tests:
    if test_in_shards:
      all_results = api.testing.test_in_shards(
          test_pool='fuchsia.tests',
          build_artifacts=build_artifacts,
          shards=shards)
    else:
      test_results = api.testing.deprecated_test(
          build_artifacts=build_artifacts,
          test_pool='fuchsia.tests',
          pave=pave,
          test_cmds=['runtests' + runtests_args] if run_tests else None,
          device_type=device_type,
          external_network=networking_for_tests,
          requires_secrets=requires_secrets,
          host_cmd=host_cmd)
      # Ensure failed_test_outputs gets filled out when tests fail.
      if test_results.summary and test_results.failed_test_outputs:
        assert test_results.failed_test_outputs['/hello']
      # Ensure passed_test_outputs gets filled out when tests pass.
      if test_results.summary and test_results.passed_test_outputs:
        assert test_results.passed_test_outputs['/hello']
      all_results = [test_results]

    with api.step.defer_results():
      for test_results in all_results:
        if upload_results:
          test_results.upload_results(
              gcs_bucket=gcs_bucket,
              process_coverage_data='profile' in variants,
              llvm_profdata=build_artifacts.llvm_profdata,
              llvm_cov=build_artifacts.llvm_cov,
              ids_txt=build_artifacts.ids,
          )
        test_results.raise_failures()

  if run_host_tests:
    test_results = api.build.test_on_host(build)
    # Ensure failed_test_outputs gets filled out when tests fail.
    if test_results.summary and test_results.failed_test_outputs:
      assert test_results.failed_test_outputs['[START_DIR]/hello']
    # Ensure passed_test_outputs gets filled out when tests pass.
    if test_results.summary and test_results.passed_test_outputs:
      assert test_results.passed_test_outputs['[START_DIR]/hello']
    test_results.raise_failures()


def GenTests(api):
  # Test cases for running Fuchsia tests as a swarming task.
  yield api.fuchsia.test(
      'isolated_tests_x64',
      properties=dict(run_tests=True),
  )
  yield api.fuchsia.test(
      'isolated_tests_x64_networking',
      properties=dict(
          run_tests=True,
          networking_for_tests=True,
      ),
  )
  yield api.fuchsia.test(
      'isolated_tests_x64_with_secrets',
      properties=dict(
          run_tests=True,
          networking_for_tests=True,
          requires_secrets=True,
      ),
  )
  yield api.fuchsia.test(
      'host_tests',
      properties=dict(run_host_tests=True),
  )
  yield api.fuchsia.test(
      'isolated_tests_arm64',
      properties=dict(
          target='arm64',
          run_tests=True,
      ),
  )
  yield api.fuchsia.test(
      'isolated_tests_no_json',
      # Test a missing summary.json file. Clear the default steps and manage
      # them manually to avoid providing the file, which is usually done by the
      # auto-included test_step_data step.
      clear_default_steps=True,
      properties=dict(run_tests=True),
      steps=[
          api.fuchsia.tasks_step_data(
              api.swarming.task_result(id='1', name='test', outputs=['out.tar'])),
      ])
  yield api.fuchsia.test(
      'isolated_tests_device',
      properties=dict(
          target='x64',
          device_type='Intel NUC Kit NUC6i3SYK',
          run_tests=True,
      ),
  )
  yield api.fuchsia.test(
      'host_cmd_test_device',
      properties=dict(
          target='x64',
          device_type='Intel NUC Kit NUC6i3SYK',
          run_tests=True,
          host_cmd=['echo', 'hello'],
      ),
  )
  yield api.fuchsia.test(
      'isolated_test_device_no_pave',
      properties=dict(
          target='x64',
          device_type='Intel NUC Kit NUC6i3SYK',
          run_tests=True,
          pave=False,
      ),
  )
  yield api.fuchsia.test(
      'isolated_tests_device_arm64',
      properties=dict(
          target='arm64',
          device_type='Khadas Vim2 Max',
          run_tests=True,
      ),
  )
  yield api.fuchsia.test(
      'isolated_test_device_arm64_no_pave',
      properties=dict(
          target='arm64',
          device_type='Khadas Vim2 Max',
          run_tests=True,
          pave=False,
      ),
  )
  yield api.fuchsia.test(
      'isolated_tests_test_failure',
      expect_failure=True,  # Failure steps injected below.
      properties=dict(run_tests=True),
      steps=[
          api.fuchsia.tasks_step_data(
              api.swarming.task_result(id='1', name='test', outputs=['out.tar'])),
          api.fuchsia.test_step_data(failure=True),
          api.step_data('task results.symbolize logs',
                        api.raw_io.stream_output('bt1\nbt2\n'))
      ])
  yield api.fuchsia.test(
      'host_tests_failure',
      expect_failure=True,  # Failure step injected below.
      properties=dict(run_host_tests=True),
      steps=[api.fuchsia.test_step_data(failure=True, host_results=True)])

  yield api.fuchsia.test(
      'isolated_tests_no_resource',
      expect_failure=True,  # Failure step injected below.
      properties=dict(run_tests=True),
      steps=[
          api.fuchsia.tasks_step_data(
              api.swarming.task_result(
                  id='1',
                  name='test',
                  state=api.swarming.TaskState.NO_RESOURCE,
              )),
      ])
  yield api.fuchsia.test(
      'isolated_tests_kernel_panic',
      expect_failure=True,  # Failure step injected below.
      properties=dict(run_tests=True),
      steps=[
          api.fuchsia.tasks_step_data(
              api.swarming.task_result(
                  id='1',
                  name='test',
                  state=api.swarming.TaskState.TIMED_OUT,
                  output='KERNEL PANIC',
              )),
      ])

  # Test cases that run no tests.
  yield api.fuchsia.test('default', properties={})
  yield api.fuchsia.test('cq', tryjob=True, properties={})

  # Various property edge cases.
  yield api.fuchsia.test(
      'goma_local_cache',
      properties=dict(goma_local_cache=True),
  )
  yield api.fuchsia.test(
      'release',
      properties=dict(build_type='release'),
  )
  yield api.fuchsia.test(
      'lto',
      properties=dict(build_type='lto'),
  )
  yield api.fuchsia.test(
      'thinlto',
      properties=dict(build_type='thinlto'),
  )
  yield api.fuchsia.test(
      'host_asan',
      properties=dict(variants=['host_asan']),
  )
  yield api.fuchsia.test(
      'asan',
      properties=dict(
          target='arm64',
          variants=['host_asan', 'asan'],
      ),
  )
  yield api.fuchsia.test(
      'zircon_args',
      properties=dict(zircon_args=['FOO=BAR']),
  )
  yield api.fuchsia.test(
      'gn_args',
      properties=dict(gn_args=['super_arg=false', 'less_super_arg=true']),
  )
  yield api.fuchsia.test(
      'ninja_targets',
      properties=dict(ninja_targets=['//target:one', '//target:two']),
  )
  yield api.fuchsia.test(
      'board',
      properties=dict(board='topaz/boards/x64.gni'),
  )
  yield api.fuchsia.test(
      'board_with_packages',
      properties=dict(
          board='topaz/boards/x64.gni', packages=['topaz/packages/default']),
  )
  yield api.fuchsia.test(
      'product',
      properties=dict(product='topaz/products/default.gni'),
  )

  # Test cases for checking out Fuchsia from a snapshot.
  yield api.fuchsia.test(
      'checkout_snapshot',
      clear_default_properties=True,
      properties=dict(
          checkout_snapshot=True,
          project='snapshots',
          target='x64',
          packages=['topaz/packages/default'],
          gcs_bucket='###fuchsia-build###',
      ),
  )
  yield api.fuchsia.test(
      'cq_checkout_snapshot',
      clear_default_properties=True,
      tryjob=True,
      properties=dict(
          project='snapshots',
          checkout_snapshot=True,
          target='x64',
          packages=['topaz/packages/default'],
      ),
  )
  # Test case for generating build traces and bloaty analysis
  yield api.fuchsia.test(
      'upload_build_metrics',
      properties=dict(
          build_type='release',
          target='x64',
          run_tests=True,
      ),
  )

  # Test case for generating test coverage
  yield api.fuchsia.test(
      'upload_test_coverage',
      properties=dict(
          build_type='release',
          target='x64',
          variants=['profile'],
          run_tests=True,
      ),
  )

  # Test case for custom Clang toolchain.
  yield api.fuchsia.test(
      'clang_toolchain_from_cipd',
      properties={
          'target': 'x64',
          'build.clang_toolchain': {
              'type': 'cipd',
              'instance': api.cipd.make_resolved_version(None),
          },
      },
  )
  yield api.fuchsia.test(
      'clang_toolchain_from_isolate',
      properties={
          'target': 'x64',
          'build.clang_toolchain': {
              'type': 'isolated',
              'instance': 'abc123',
          },
      },
  )

  # Test cases for testing in shards.
  # TODO(IN-984): during mass clean-up, move this into into api.testing.test_api.
  testrunner_outputs = [
      'out.tar', 'testrunner-stdout.txt', 'testrunner-stderr.txt',
  ]
  def test_task_data(*shard_names):
    results = []
    step_data = api.step_data(None)
    for idx, name in enumerate(shard_names):
      results.append(api.swarming.task_result(
          id=str(idx), name=name, outputs=testrunner_outputs)
      )
      step_data += api.fuchsia.test_step_data(shard_name=name)
    step_data += api.fuchsia.tasks_step_data(*results)
    return step_data


  for target in TARGETS:
    yield api.fuchsia.test(
        'test_in_shards_success_%s' % target,
        clear_default_steps=True,
        properties=dict(
            run_tests=True,
            test_in_shards=True,
            target=target,
        ),
        steps=[
            api.fuchsia.shards_step_data(shards=[
                api.testsharder.shard(
                    name='fuchsia-0000',
                    tests=[
                        api.testsharder.test(
                            name='test0',
                            location='/path/to/test0',
                            os='fuchsia',
                        )
                    ],
                    dimensions=dict(device_type='Generic Hardware'),
                ),
                api.testsharder.shard(
                    name='fuchsia-0001',
                    tests=[
                        api.testsharder.test(
                            name='test1',
                            location='/path/to/test1',
                            os='fuchsia',
                        )
                    ],
                    dimensions=dict(device_type='QEMU'),
                ),
                api.testsharder.shard(
                    name='fuchsia-0002',
                    tests=[api.testsharder.test(
                        name='test2',
                        location='/path/to/test2',
                        os='linux',
                    )],
                    dimensions=dict(os='Linux'),
                ),
            ], load_back=False),
            test_task_data('fuchsia-0000', 'fuchsia-0001', 'fuchsia-0002'),
        ])

  yield (api.fuchsia.test(
      'test_with_shards_arm64_host_driven',
      clear_default_steps=True,
      properties=dict(
          run_tests=True,
          target='arm64',
          test_in_shards=True,
      ),
      steps=[
          api.fuchsia.shards_step_data(shards=[
              api.testsharder.shard(
                  name='Vim2',
                  tests=[api.testsharder.test(
                      name='test',
                      location='/path/to/test',
                      os='linux',
                  )],
                  dimensions=dict(device_type='Khadas Vim2 Max'),
              ),
          ], load_back=False),
          test_task_data('Vim2'),
      ]) +
      api.properties(**{'experimental.host_driven': True})
  )


  yield api.fuchsia.test(
      'test_with_Linux_shard',
      clear_default_steps=True,
      properties=dict(
          run_tests=True,
          test_in_shards=True,
      ),
      steps=[
          api.fuchsia.shards_step_data(shards=[
              api.testsharder.shard(
                  name='Linux',
                  tests=[
                      api.testsharder.test(
                          name='test',
                          location='/path/to/test',
                          os='linux',
                          deps=['/path/to/dep'],
                      )
                  ],
                  dimensions=dict(os='Linux'),
              ),
          ], load_back=False),
          test_task_data('Linux'),
      ])

  yield api.fuchsia.test(
      'test_with_Linux_shard_builder_tester_api',
      clear_default_steps=True,
      properties=dict({
          'run_tests':True,
          'test_in_shards':True,
          'experimental.builder_tester':True,
      }),
      steps=[
          api.fuchsia.shards_step_data(shards=[
              api.testsharder.shard(
                  name='Linux',
                  tests=[
                      api.testsharder.test(
                          name='test',
                          location='/path/to/test',
                          os='linux',
                          deps=['/path/to/dep'],
                      )
                  ],
                  dimensions=dict(os='Linux'),
              ),
          ]),
          test_task_data('Linux'),
      ])

  yield api.fuchsia.test(
      'test_in_shards_mixed_failure',
      clear_default_steps=True,
      properties=dict(
          run_tests=True,
          test_in_shards=True,
      ),
      steps=[
          api.fuchsia.shards_step_data(shards=[
              api.testsharder.shard(
                  name='fuchsia-0000',
                  tests=[
                      api.testsharder.test(
                          name='test0',
                          location='/path/to/test0',
                          os='fuchsia',
                      )
                  ],
                  dimensions=dict(device_type='QEMU'),
              ),
              api.testsharder.shard(
                  name='fuchsia-0001',
                  tests=[
                      api.testsharder.test(
                          name='test1',
                          location='/path/to/test1',
                          os='fuchsia',
                      )
                  ],
                  dimensions=dict(device_type='NUC'),
              ),
              api.testsharder.shard(
                  name='fuchsia-0002',
                  tests=[
                      api.testsharder.test(
                          name='test2',
                          location='/path/to/test2',
                          os='fuchsia',
                      )
                  ],
                  dimensions=dict(device_type='QEMU'),
              ),
          ], load_back=False),
          api.fuchsia.tasks_step_data(
              api.swarming.task_result(
                id='610', name='fuchsia-0000', outputs=testrunner_outputs,
              ),
              api.swarming.task_result(
                id='710', name='fuchsia-0001', outputs=testrunner_outputs,
              ),
              api.swarming.task_result(
                  id='810',
                  name='fuchsia-0002',
                  state=api.swarming.TaskState.TIMED_OUT,
              ),
          ),
          api.fuchsia.test_step_data(shard_name='fuchsia-0000'),
          api.fuchsia.test_step_data(shard_name='fuchsia-0001', failure=True),
      ])
