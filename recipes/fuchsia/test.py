# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running fuchsia's tests."""

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/fuchsia',
    'infra/testsharder',
    'infra/testing',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

PROPERTIES = {
    'build_artifact_hash':
        Property(
            kind=str,
            help='Hash for which build artifact may be downloaded',
            default='abc'),
    'gcs_bucket':
        Property(
            kind=str,
            help='GCS bucket for uploading test results',
            default=''),
}


def RunSteps(api, build_artifact_hash, gcs_bucket):
  tryjob = api.properties.get('tryjob')

  # Handle illegal settings around secrets.
  if api.testing.requires_secrets:
    if tryjob or api.testing.device_type != 'QEMU':
      raise api.step.InfraFailure(
          'the secrets pipeline is only supported in CI and on QEMU')

  assert build_artifact_hash

  upload_results = not tryjob and gcs_bucket

  build_artifacts = api.testing.BuildArtifacts.download(api, build_artifact_hash)

  # Run all the tests
  all_results = api.testing.test(build_artifacts)

  # Upload test results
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


def GenTests(api):
  # Test cases for testing in shards.
  # TODO(IN-984): during mass clean-up, move this into into api.testing.test_api.
  testrunner_outputs = [
      'out.tar',
      'testrunner-stdout.txt',
      'testrunner-stderr.txt',
  ]

  yield api.fuchsia.test(
      'basic',
      clear_default_steps=True,
      properties={
          'checkout.use_snapshot': True,
          'experimental.builder_tester': True,
          'test.test_in_shards': True,
          'gcs_bucket': 'fuchsia-infra',
      },
      steps=[
          api.testing.shards_step_data(shards=[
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
          ]),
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
          api.testing.args_test_data(),
      ])

  yield api.testing.test(
      'cq_requires_secrets',
      tryjob=True,
      # Secrets are not supported for tryjobs.
      expect_failure=True,
      clear_default_steps=True,
      properties={
          'test.requires_secrets': True,
      },
  )