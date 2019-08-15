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

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.buildbucket.proto import rpc as rpc_pb2
from PB.recipe_modules.recipe_engine.led.properties import InputProperties as LedInputProperties

# The name of the output property subbuliders must generate. It is an isolated
# hash for the isolated containing build artifacts for testing.
BUILD_ARTIFACT_HASH_PROPERTY = 'build_artifact_hash'

DEPS = [
    'infra/build',
    'infra/fuchsia',
    'infra/testing',
    'infra/testsharder',
    'recipe_engine/buildbucket',
    'recipe_engine/file',
    'recipe_engine/isolated',
    'recipe_engine/json',
    'recipe_engine/led',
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


def _BuildWithLed(api, builder_name, properties, presentation):
  parent = api.buildbucket.build.builder
  led_data = api.led(
      'get-builder',
      'luci.%s.%s:%s' % (parent.project, parent.bucket, builder_name))
  edit_args = []
  for k, v in properties.items():
    edit_args.extend(['-p', '%s=%s' % (k, api.json.dumps(v))])
  led_data = led_data.then('edit', *edit_args)
  led_data = api.led.inject_input_recipes(led_data)
  launch_res = led_data.then('launch')
  task_id = launch_res.result['swarming']['task_id']
  swarming_result = api.swarming.collect(
      'collect', [task_id], output_dir=api.path['cleanup'])[0]
  # Led launch ensures this file is present in the task root dir.
  build_proto_path = swarming_result.output_dir.join('build.proto.json')
  build_proto_json = api.file.read_text('read build.proto.json',
                                        build_proto_path)
  build_proto = build_pb2.Build()
  presentation.logs['build.proto.json'] = build_proto_json.splitlines()
  try:
    json_format.Parse(build_proto_json, build_proto)
  except json_format.ParseError as e:
    build_proto.status = common_pb2.INFRA_FAILURE
    build_proto.summary_markdown = 'Failed to parse build.proto.json: %s' % e

  url = 'https://ci.chromium.org/swarming/task/%s?server=%s' % (
      task_id, launch_res.result['swarming']['host_name'])
  return build_proto, url


def _BuildWithBuildBucket(api, builder_name, properties):
  parent = api.buildbucket.build.builder
  req = api.buildbucket.schedule_request(
      builder=builder_name,
      project=parent.project,
      bucket=parent.bucket,
      properties=properties,
  )
  build = api.buildbucket.schedule([req], step_name='schedule')[0]
  builds_dict = api.buildbucket.collect_builds(
      [build.id],
      step_name='collect',
  )
  return builds_dict[build.id], 'https://ci.chromium.org/b/%s' % build.id


def RunBuildSteps(api, presentation, gcs_bucket):
  properties = {
      'gcs_bucket': gcs_bucket,
      'parent_id': str(api.buildbucket.build.id),
  }
  properties.update(
      ExtractKeysByPrefix(
          api.properties.thaw(),
          'checkout.',
          'build.',
      ))
  builder_name = '{}-subbuild'.format(api.buildbucket.build.builder.builder)
  # If this task was launched by led, we launch the child with led as well.
  # This lets us ensure that the parent and child use the same version of
  # the recipes code, which is needed for testing.
  if api.led.launched_by_led:
    output_build, build_url = _BuildWithLed(api, builder_name, properties,
                                            presentation)
  else:
    output_build, build_url = _BuildWithBuildBucket(api, builder_name,
                                                    properties)
  presentation.links[builder_name] = build_url
  if output_build.status != common_pb2.SUCCESS:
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

    if 'profile' in build_artifacts.variants:  # pragma: no cover
      api.testing.process_coverage(
          test_results=all_results,
          ids_txt=build_artifacts.ids,
          llvm_profdata=build_artifacts.llvm_profdata,
          llvm_cov=build_artifacts.llvm_cov,
          gcs_bucket=gcs_bucket)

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
      build (build_pb2.Build): The build to schedule and collect from.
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

  def child_led_steps(api, build):
    """Generates step data to schedule and collect from a child build

    Args:
      build (build_pb2.Build): The build to schedule and collect from.
    """
    # TODO(olivernewman): Our recipe shouldn't be dealing with the
    # internals of led data, but right now there's no LedTestApi.
    # Create a LedTestApi and eliminate most of this code here.
    job_slice = {
        'userland': {
            'recipe_cipd_source': {
                'package': 'foo/pkg',
                'version': 'refs/heads/master',
            },
            'recipe_properties': {},
        },
    }
    builder_data = {
        'top_level': {
            'name': 'led: bb-1-{}'.format(build.builder.builder),
        },
        'job_slices': [job_slice],
    }
    result = api.step_data(
        'build.led get-builder', stdout=api.json.output(builder_data))

    job_slice['userland']['recipe_properties'][
        'gcs_bucket'] = api.fuchsia.DEFAULT_GCS_BUCKET
    # The buildbucket test API returns the same ID for all the builds, so in fact the parent
    # ID and the child ID are going to be the same for us.
    job_slice['userland']['recipe_properties']['parent_id'] = build.id
    result += api.step_data(
        'build.led edit', stdout=api.json.output(builder_data))

    # There's no TestLedApi so we can't access the actual hash value here :-(
    job_slice['userland']['recipe_isolated_hash'] = 'new hash'
    result += api.step_data(
        'build.led edit (2)', stdout=api.json.output(builder_data))

    launch_data = {
        'swarming': {
            'host_name': 'chromium-swarm.appspot.com',
            'task_id': '77',
        }
    }
    result += api.step_data(
        'build.led launch', stdout=api.json.output(launch_data))
    result += api.step_data(
        'build.read build.proto.json',
        stdout=api.json.output(json_format.MessageToDict(build)))
    return result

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
      'build_with_led',
      clear_default_steps=True,
      properties={
          '$recipe_engine/led':
              LedInputProperties(
                  launched_by_led=True,
                  isolated_input=LedInputProperties.IsolatedInput(
                      hash='abc123',
                      namespace='default-gzip',
                      server='isolateserver.appspot.com')),
      },
      steps=[
          child_led_steps(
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
