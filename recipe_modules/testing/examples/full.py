# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from contextlib import contextmanager

from recipe_engine.config import Enum, List, ReturnSchema, Single
from recipe_engine.recipe_api import Property

import re

DEPS = [
    'infra/build',
    'infra/checkout',
    'infra/experimental',
    'infra/fuchsia',
    'infra/testing',
    'infra/testsharder',
    'recipe_engine/isolated',
    'recipe_engine/file',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/raw_io',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

PROPERTIES = {
    'variants':
        Property(
            kind=List(basestring),
            help='--variant arguments to gen.py',
            default=[]),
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


def RunSteps(api, run_tests, test_in_shards, pave, device_type, runtests_args,
             networking_for_tests, requires_secrets, host_cmd, gcs_bucket,
             variants, run_host_tests):
  upload_results = gcs_bucket is not ''
  checkout = api.checkout.CheckoutResults(
      api=api,
      root_dir=api.path['start_dir'],
      snapshot_file=None,
      is_from_snapshot=False)
  build = api.build.deprecated_build(
      build_dir=api.path['start_dir'].join('out'),
      checkout=checkout,
      target='arm64',
      build_type='debug',
      packages=['topaz/packages/default'],
  )

  shards = None
  if test_in_shards or api.testing.tests_in_shards:
    # Run the testsharder to collect test specifications and shard them.
    shards = api.testsharder.execute(
        'create test shards',
        build_dir=build.fuchsia_build_dir,
        tags=('a-tag',),
    )

  build_artifacts = build.get_artifacts(shards)
  if api.experimental.builder_tester:
    # TODO(IN-1006): Split the recipe into build.py and test.py at this point.
    if api.build.run_tests:
      hash = build_artifacts.isolate(api)
      build_artifacts = api.testing.BuildArtifacts.download(api, hash)

  if api.experimental.builder_tester:
    if api.build.run_tests:
      api.testing.test(build_artifacts)
  else:
    if run_tests:
      if test_in_shards:
        all_results = api.testing.test_in_shards(
            test_pool='fuchsia.tests',
            build_artifacts=build_artifacts,
            shards=shards,
        )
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

  api.testing.networking_for_tests
  api.testing.requires_secrets
  api.testing.device_type

  if (run_host_tests):
    test_results = api.build.test_on_host(build)

  hash = build_artifacts.isolate(api)
  build_artifacts = api.testing.BuildArtifacts.download(api, hash)
  build_artifacts.build_type
  build_artifacts.variants

  api.testing.test_api.shards_step_data(
    [api.testsharder.test_api.test(
        name='test0',
        location='/path/to/test0',
        os='fuchsia',
    )])


def GenTests(api):
  # Test cases for running Fuchsia tests as a swarming task.
  yield api.fuchsia.test(
      'isolated_tests_x64',
      properties=dict(run_tests=True),
  )
  yield api.fuchsia.test(
      'isolated_tests_x64_builder_tester_split',
      properties=dict({
          'build.run_tests': True,
          'experimental.builder_tester': True
      }),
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
  ) + api.path.exists(api.path['start_dir'].join('out', 'arm64', 'secret_specs'))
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
              api.swarming.task_result(
                  id='1', name='test', outputs=['out.tar'])),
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
              api.swarming.task_result(
                  id='1', name='test', outputs=['out.tar'])),
          api.fuchsia.test_step_data(failure=True),
          api.step_data('task results.symbolize logs',
                        api.raw_io.stream_output('bt1\nbt2\n'))
      ])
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
  # Test cases for testing in shards.
  # TODO(IN-984): during mass clean-up, move this into into api.testing.test_api.
  testrunner_outputs = [
      'out.tar',
      'testrunner-stdout.txt',
      'testrunner-stderr.txt',
  ]
  def test_task_data(*shard_names):
    results = []
    step_data = api.step_data(None)
    for idx, name in enumerate(shard_names):
      results.append(
          api.swarming.task_result(
              id=str(idx), name=name, outputs=testrunner_outputs))
      step_data += api.fuchsia.test_step_data(shard_name=name)
    step_data += api.fuchsia.tasks_step_data(*results)
    return step_data
  yield api.fuchsia.test(
      'test_in_shards_success',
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
                          os='linux',
                      )
                  ],
                  dimensions=dict(os='Linux'),
              ),
          ]),
          test_task_data('fuchsia-0000', 'fuchsia-0001'),
      ])
  yield api.fuchsia.test(
      'test_in_shards_success_builder_tester_split',
      clear_default_steps=True,
      properties=dict({
          'build.run_tests': True,
          'test.test_in_shards': True,
          'experimental.builder_tester': True
      }),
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
                          os='linux',
                      )
                  ],
                  dimensions=dict(os='Linux'),
              ),
          ]),
          test_task_data('fuchsia-0000', 'fuchsia-0001'),
      ])
  yield (api.fuchsia.test(
      'test_with_shards_arm64',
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
                  tests=[
                      api.testsharder.test(
                          name='test',
                          location='/path/to/test',
                          os='linux',
                      )
                  ],
                  dimensions=dict(device_type='Khadas Vim2 Max'),
              ),
          ], load_back=False),
          test_task_data('Vim2'),
      ]))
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
          ], load_back = False),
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
                  id='610',
                  name='fuchsia-0000',
                  outputs=testrunner_outputs,
              ),
              api.swarming.task_result(
                  id='710',
                  name='fuchsia-0001',
                  outputs=testrunner_outputs,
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
  yield api.fuchsia.test(
      'host_tests',
      properties=dict(run_host_tests=True),
  )
