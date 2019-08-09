# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
""" fuchsia.py - Builds and optionally tests the Fuchsia system.

#### Bootstrapping Execution:

The fuchsia recipe uses a text protocol buffer message as a configuration file.
It fetches the config for the current task from the project-under-test's Gitiles
repository. It determines the correct Gitiles host, project, and ref to use from
the task's Buildbucket build input to ensure it retrieves the correct config for
a pending change vs a committed change. The spec file's path relative to the
project root directory is given as a recipe property.

#### Execution phases:

##### Checkout:

Fuchsia checkouts are made with Jiri. First, a manifest is imported from an
"integration" repository, whose sole purpose is to store the names, locations,
revisions, etc of build inputs. The workspace is initialized from this manifest.

Next the patchset or commit to the project(s) being verified is applied to the
workspace, overwriting any preexisting project(s) sources.

##### Build:

TODO(kjharland, IN-1102)

##### Test:

TODO(kjharland, IN-1102)
"""

from google.protobuf import json_format

from recipe_engine.recipe_api import Property

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.buildbucket.proto import rpc as rpc_pb2

# The name of the output property subbuliders must generate. It is an isolated
# hash for the isolated containing build artifacts for testing.
BUILD_ARTIFACT_HASH_PROPERTY = 'build_artifact_hash'

DEPS = [
    'infra/build',
    'infra/fuchsia',
    'infra/testing',
    'infra/testsharder',
    'recipe_engine/buildbucket',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/step',
    'recipe_engine/swarming',
]

PROPERTIES = {
    'run_tests':
        Property(kind=bool, help='Whether to run tests', default=False),
    'gcs_bucket':
        Property(
            kind=str,
            help='GCS bucket to upload build and test results to',
            default=''),
}


def RunSteps(api, run_tests, gcs_bucket):
  run_tests = run_tests or api.properties.get('build.run_tests', False)
  if run_tests:
    RunBuildAndTestSteps(api, gcs_bucket)
  else:
    RunBuildOnlySteps(api, gcs_bucket)


def RunBuildOnlySteps(api, gcs_bucket):
  with api.step.nest('build') as build_step:
    RunBuildSteps(api, build_step.presentation, gcs_bucket)


def RunBuildAndTestSteps(api, gcs_bucket):
  with api.step.nest('build') as build_step:
    build = RunBuildSteps(api, build_step.presentation, gcs_bucket)
    build_artifacts = CollectBuildArtifacts(api, build)

  with api.step.nest('test'):
    RunTestSteps(api, build_artifacts, gcs_bucket)


def RunBuildSteps(api, presentation, gcs_bucket):
  properties = ExtractKeysByPrefix(
      api.properties.thaw(),
      'checkout.',
      'build.',
  )
  builder_name = '{}-subbuild'.format(api.buildbucket.build.builder.builder)
  build = ScheduleChildBuild(api, builder_name, gcs_bucket, **properties)
  presentation.links[build.builder.builder] = ('https://ci.chromium.org/b/%s' %
                                               build.id)
  builds_dict = api.buildbucket.collect_builds(
      [build.id],
      step_name='collect',
  )
  output_build = builds_dict[build.id]
  if output_build.status == common_pb2.FAILURE:
    raise api.step.StepFailure('build failed')
  return output_build


def RunTestSteps(api, build_artifacts, gcs_bucket):
  tryjob = len(api.buildbucket.build_input.gerrit_changes) > 0

  # Handle illegal settings around secrets.
  if api.testing.requires_secrets:
    if tryjob or api.testing.device_type != 'QEMU':
      raise api.step.InfraFailure(
          'the secrets pipeline is only supported in CI and on QEMU')

  # TODO(IN-899) Retry this step a number of times before completely failing.
  all_results = api.testing.test(build_artifacts)

  # Upload test results
  if gcs_bucket and not tryjob:
    for test_results in all_results:
      test_results.upload_results(gcs_bucket=gcs_bucket)

    if 'profile' in build_artifacts.variants: # pragma: no cover
      api.testing.process_coverage(
          test_results=all_results,
          ids_txt=build_artifacts.ids,
          llvm_profdata=build_artifacts.llvm_profdata,
          llvm_cov=build_artifacts.llvm_cov,
          gcs_bucket=gcs_bucket
      )

  # Raise test failures
  with api.step.defer_results():
    for test_results in all_results:
      test_results.raise_failures()


def CollectBuildArtifacts(api, build):
  """Downloads isolated build artifacts from a build.

    The build must have the outgoing property BUILD_ARTIFACT_HASH_PROPERTY.

    Args:
      build (Build): The Buildbucket build that produced the artifacts.

    Returns:
      FuchsiaTestApi.BuildArtifacts

    Raises:
      A StepFailure if no BUILD_ARTIFACT_HASH_PROPERTY is found.
    """
  props = json_format.MessageToDict(build.output.properties)
  build_artifact_hash = props.get(BUILD_ARTIFACT_HASH_PROPERTY)
  if not build_artifact_hash:
    raise api.step.StepFailure('no `%s` property found' %
                               BUILD_ARTIFACT_HASH_PROPERTY)
  return api.build.BuildArtifacts.download(api, build_artifact_hash)


def ExtractKeysByPrefix(input_dict, *prefixes):
  """Extract all keys from inDict that start with any of the given prefixes"""
  return {
      k: v for k, v in input_dict.iteritems()
      for prefix in prefixes
      if k.startswith(prefix)
  }


def ScheduleChildBuild(api, builder_name, gcs_bucket, **properties):
  """Schedules a buildbucket job for a builder.

  The build receives these input properties by default:
    gcs_bucket: The name of the GCS bucket to upload data to.
    parent_id: String ID of this build.

  These properties are overridden by the same ones in the input properties.

  Args:
    builder_name (str): The name of the builder to trigger
    properties (Dict): The set of properties to pass to the builder.
    gcs_bucket (str): The name of the GCS bucket to upload results to.

  Returns:
     A Buildbucket Build (https://chromium.googlesource.com/infra/luci/luci-go/+/master/buildbucket/proto/build.proto)
  """
  assert builder_name, "builder_name is required"
  final_properties = {
      'gcs_bucket': gcs_bucket,
      'parent_id': str(api.buildbucket.build_id),
  }
  final_properties.update(properties)
  parent = api.buildbucket.build.builder
  req = api.buildbucket.schedule_request(
      builder=builder_name,
      project=parent.project,
      bucket=parent.bucket,
      properties=final_properties,
  )
  return api.buildbucket.schedule([req], step_name='schedule')[0]


def GenTests(api):

  def ci_build_message(api, output_props=None, **kwargs):
    """Generates a Buildbucket Build message.

    Args:
      output_props (Dict): output properties to set on the build.
      kwargs: Forwarded to BuildbucketApi.ci_build_message.

    See BuildBucketTestApi.ci_build_message for full parameter documentation.
    """
    msg = api.buildbucket.ci_build_message(**kwargs)
    msg.output.properties.update(output_props if output_props else {})
    return msg

  def child_build_steps(api, build):
    """Generates step data to schedule and collect from a child build

    Args:
      build (Build): The build to schedule and collect from (https://chromium.googlesource.com/infra/luci/luci-go/+/master/buildbucket/proto/build.proto)
    """
    mock_schedule_data = api.buildbucket.simulated_schedule_output(
        step_name='build.schedule',
        batch_response=rpc_pb2.BatchResponse(
            responses=[dict(schedule_build=dict(id=build.id))],),
    )
    mock_collect_data = api.buildbucket.simulated_collect_output(
        step_name='build.collect',
        builds=[build],
    )
    return mock_schedule_data + mock_collect_data

  yield api.fuchsia.test(
      'successful_build_and_test',
      clear_default_steps=True,
      properties=dict(run_tests=True,),
      steps=[
          child_build_steps(
              api=api,
              build=ci_build_message(
                  api=api,
                  output_props={BUILD_ARTIFACT_HASH_PROPERTY: 'abc'},
                  status='SUCCESS',
              ),
          ),
          api.override_step_data(
              'test.collect',
              api.swarming.collect([
                  api.swarming.task_result(
                      id='610',
                      name='QEMU',
                      outputs=['out.tar'],
                  ),
              ])),
      ])

  yield api.fuchsia.test(
      'build_failed',
      clear_default_steps=True,
      properties=dict(),
      steps=[
          child_build_steps(
              api=api,
              build=ci_build_message(
                  api=api,
                  output_props={BUILD_ARTIFACT_HASH_PROPERTY: 'abc'},
                  status='FAILURE',
              ),
          ),
      ])

  yield api.fuchsia.test(
      'build_passed_but_hash_is_missing',
      clear_default_steps=True,
      properties=dict(run_tests=True,),
      steps=[
          child_build_steps(
              api=api,
              build=ci_build_message(
                  api=api,
                  status='SUCCESS',
              ),
          )
      ])

  # Test cases for exercising the secrets pipeline.
  yield api.fuchsia.test(
      'requires_secrets_illegaly',
      clear_default_steps=True,
      properties={
          'build.run_tests': True,
          'test.requires_secrets': True,
          'test.device_type': 'NUC',
      },
      steps=[
          child_build_steps(
              api=api,
              build=ci_build_message(
                  api=api,
                  status='SUCCESS',
                  output_props={BUILD_ARTIFACT_HASH_PROPERTY: 'abc'},
              ),
          ),
      ])
