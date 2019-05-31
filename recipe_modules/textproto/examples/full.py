# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from google.protobuf import text_format as textpb

from PB.recipe_modules.infra.textproto.examples.specs import ExampleSpec
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/textproto',
    'infra/gitiles',
    'recipe_engine/buildbucket',
    'recipe_engine/file',
    'recipe_engine/path',
    'recipe_engine/properties',
    'recipe_engine/url',
    'recipe_engine/raw_io',
]

PROPERTIES = {
    'test': Property(kind=str, help='the name of the test case to run'),
}

TestProtoMessage = textpb.MessageToString(ExampleSpec(value='example_value'))


class TestBed(object):
  """A Helper class for unit testing TextProtoApiMethods"""

  def __init__(self):
    self._tests = {}

  def register(self, api, name, handler, build):
    self._tests[name] = {
        "handler": handler,
        "build": build,
    }
    return api.test(name) + api.properties(test=name)

  def run(self, api, name):
    test = self._tests[name]
    test['handler'](api, test['build'])


# Global Test bed for all cases in this example.
testbed = TestBed()


def RunSteps(api, test):
  testbed.run(api, test)


def ExpectSuccess(api, build):
  message = api.textproto.load_from_build(
      build=build,
      spec_remote="https://fuchsia.googlesource.com/fuchsia",
      spec_dir="specs",
      Type=ExampleSpec,
  )
  assert textpb.MessageToString(message) == TestProtoMessage, message


def ExpectNotFoundError(api, build):
  try:
    api.textproto.load_from_build(
        build=build,
        spec_remote="https://fuchsia.googlesource.com/fuchsia",
        spec_dir="specs",
        Type=ExampleSpec,
    )
  except api.textproto.NotFoundError:
    pass


def ExpectParseError(api, build):
  try:
    api.textproto.load_from_build(
        build=build,
        spec_remote="https://fuchsia.googlesource.com/fuchsia",
        spec_dir="specs",
        Type=ExampleSpec,
    )
  except api.textproto.ParseError:
    pass


def GenTests(api):
  example_build = build_pb2.Build(
      input=build_pb2.Build.Input(
          gitiles_commit=common_pb2.GitilesCommit(
              host='fuchsia.googlesource.com',
              project='project',
              ref='refs/heads/master',
              id='deadbeef',
          ),),)

  spec_name = 'spec.cfg'

  #yapf:disable
  yield (
      testbed.register(
          api,
          name="spec_file_not_found",
          handler=ExpectNotFoundError,
          build=example_build) +
      api.properties(spec_path=spec_name)  +
      api.step_data('build_init', retcode=2)
  )
  yield (
      testbed.register(
          api,
          name="fatal_error",
          handler=ExpectNotFoundError,
          build=example_build) +
      api.properties(spec_path=spec_name)  +
      api.step_data('build_init', retcode=1)
  )
  yield (
      testbed.register(
          api,
          name="spec_file_is_empty",
          handler=ExpectParseError,
          build=example_build) +
      api.properties(spec_path=spec_name)  +
      api.step_data('build_init', retcode=0, stdout=api.raw_io.output(''))
  )
  yield (
      testbed.register(
          api,
          name="parse_error",
          handler=ExpectParseError,
          build=example_build) +
      api.properties(spec_path=spec_name)  +
      api.step_data('build_init', retcode=0, stdout=api.raw_io.output('not a proto'))
  )
  yield (
      testbed.register(
          api,
          name="spec_file_is_ok",
          handler=ExpectSuccess,
          build=example_build) +
      api.properties(spec_path=spec_name)  +
      api.step_data('build_init', retcode=0, stdout=api.raw_io.output(TestProtoMessage))
  )
  #yapf:enable
