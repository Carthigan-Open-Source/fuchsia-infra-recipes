# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

from google import protobuf
from google.protobuf import json_format

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.buildbucket.proto import rpc as rpc_pb2

TEST_ATTEMPT_COUNT = 3

import pdb

#TODO Make this constant importable for fuchsia.py and fuchsia_new.py
BUILD_ARTIFACT_HASH_PROPERTY = 'build_artifact_hash'

DEPS = [
    'recipe_engine/buildbucket',
    'recipe_engine/properties',
    'recipe_engine/step',
]

def RunSteps(api):
  with api.step.nest('build') as build_step:
    builder_build = RunBuild(api)
    build_step.presentation.links[builder_build.builder.builder] = (
        'https://ci.chromium.org/b/%s' % builder_build.id)
    if builder_build.status == common_pb2.FAILURE:
      raise api.step.StepFailure('Build failed')

  builder_properties = json_format.MessageToDict(
      builder_build.output.properties)

  build_artifact_hash = builder_properties.get(BUILD_ARTIFACT_HASH_PROPERTY)
  if not build_artifact_hash:
    raise api.step.StepFailure('no `%s` property found' % BUILD_ARTIFACT_HASH_PROPERTY)

  with api.step.nest('test') as test_step:
    success = False
    for i in range(TEST_ATTEMPT_COUNT):
      with api.step.nest('attempt %d' % i):
        tester_build = RunTest(api, build_artifact_hash)
        test_step.presentation.links["%s - attempt %d" % (tester_build.builder.builder, i)] = (
            'https://ci.chromium.org/b/%s' % tester_build.id)
        if tester_build.status == common_pb2.SUCCESS:
          success = True
          break
        else:
          test_step.presentation.status = api.step.FAILURE

    if not success:
      raise api.step.StepFailure(
          'tests failed after %d attempts' % TEST_ATTEMPT_COUNT)

def RunBuild(api):
  builder_name = api.buildbucket.build.builder.builder + '-build'
  properties = ExtractKeysByPrefix(api.properties.thaw(), 'checkout.', 'build.')
  return RunChildJob(
    api=api,
    builder_name=builder_name,
    **properties
  )

def RunTest(api, build_artifact_hash):
  tester_name = api.buildbucket.build.builder.builder + '-test'
  properties =ExtractKeysByPrefix(api.properties.thaw(), 'test.')
  properties.update({BUILD_ARTIFACT_HASH_PROPERTY: build_artifact_hash})
  return RunChildJob(
    api=api,
    builder_name=tester_name,
    **properties
  )

def ExtractKeysByPrefix(inDict, *prefixes):
  """Extract all keys from inDict that start with any of the given prefixes"""
  return {
    k:v for k,v in inDict.iteritems()
    for prefix in prefixes
    if k.startswith(prefix)
  }

def RunChildJob(api, builder_name, **properties):
  """Runs a child buildbucket job."""
  final_properties = {
    'gcs_bucket': api.properties.get('gcs_bucket'),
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
  return api.buildbucket.run([req], step_name='run')[0]

def GenTests(api):
  def mock_run(api, step_name, status='SUCCESS', output_props=None):
    build_id = 123
    mock_schedule_data = api.buildbucket.simulated_schedule_output(
      rpc_pb2.BatchResponse(
          responses=[dict(schedule_build=dict(id=build_id))],
      ),
      step_name=step_name + '.schedule')

    build = api.buildbucket.ci_build_message(status=status, build_id=build_id)
    build.output.properties.update(output_props if output_props else {})

    mock_collect_data = api.buildbucket.simulated_collect_output(
      [build],
      step_name=step_name + '.collect')
    return mock_schedule_data + mock_collect_data

  yield api.test('build success, test failed at first try') + \
        mock_run(api, 'build.run', output_props={BUILD_ARTIFACT_HASH_PROPERTY: 'abc'}) + \
        mock_run(api, 'test.attempt 0.run', status='FAILURE')

  yield api.test('build success, test failed for all 3 attempts') + \
        mock_run(api, 'build.run', output_props={BUILD_ARTIFACT_HASH_PROPERTY: 'abc'}) + \
        mock_run(api, 'test.attempt 0.run', status='FAILURE') + \
        mock_run(api, 'test.attempt 1.run', status='FAILURE') + \
        mock_run(api, 'test.attempt 2.run', status='FAILURE')

  yield api.test('build failed') + \
        mock_run(api, 'build.run', status='FAILURE')

  yield api.test('build artifact hash not found') + \
        mock_run(api, 'build.run')
