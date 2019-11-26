# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.recipe_modules.fuchsia.spec.examples.specs import ExampleSpec
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2

from recipe_engine.recipe_api import Property

DEPS = [
    'fuchsia/spec',
    'fuchsia/gitiles',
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

TestProtoMessage = ExampleSpec(value='example_value')


class TestBed(object):
  """A Helper class for unit testing SpecApiMethods"""

  def __init__(self):
    self._tests = {}

  def register(self, api, name, handler, build, revision=None):
    self._tests[name] = {
        'handler': handler,
        'build': build,
        'revision': revision,
    }
    return api.test(name) + api.properties(test=name)

  def run(self, api, name):
    test = self._tests[name]
    if test['revision']:
      test['handler'](api, test['build'], test['revision'])
    else:
      test['handler'](api, test['build'])


# Global Test bed for all cases in this example.
testbed = TestBed()


def RunSteps(api, test):
  testbed.run(api, test)


def expect_success(api, build, expected_revision=None):
  message, revision = api.spec.get_spec_revision_from_build(
      build=build,
      spec_remote='https://fuchsia.googlesource.com/fuchsia',
      spec_dir='specs',
      Type=ExampleSpec,
  )
  assert message == TestProtoMessage, message
  expected_revision = expected_revision or 'deadbeef'
  assert revision == expected_revision, 'actual rev:%s, expected:%s' % (
      revision, expected_revision)
  message2 = api.spec.load_from_build(
      build=build,
      spec_remote='https://fuchsia.googlesource.com/fuchsia',
      spec_dir='specs',
      Type=ExampleSpec,
      spec_revision=revision,
  )
  assert message2 == message


def expect_not_found_error(api, build):
  try:
    api.spec.load_from_build(
        build=build,
        spec_remote='https://fuchsia.googlesource.com/fuchsia',
        spec_dir='specs',
        Type=ExampleSpec,
    )
  except api.spec.NotFoundError:
    pass


def expect_parse_error(api, build):
  try:
    api.spec.load_from_build(
        build=build,
        spec_remote='https://fuchsia.googlesource.com/fuchsia',
        spec_dir='specs',
        Type=ExampleSpec,
    )
  except api.spec.ParseError:
    pass


def GenTests(api):
  example_build = build_pb2.Build(
      input=build_pb2.Build.Input(
          gitiles_commit=common_pb2.GitilesCommit(
              host='fuchsia.googlesource.com',
              project='project',
              ref='refs/heads/master',
              id='deadbeef1',
          )))

  spec_name = 'spec.cfg'

  #yapf:disable
  # Use HEAD (deadbeef) for projects different from spec_remote
  yield (
      testbed.register(
          api,
          name='spec_file_not_found',
          handler=expect_not_found_error,
          build=example_build) +
      api.properties(spec_path=spec_name)  +
      api.spec.spec_not_found()
  )
  yield (
      testbed.register(
          api,
          name='fatal_error',
          handler=expect_not_found_error,
          build=example_build) +
      api.properties(spec_path=spec_name)  +
      api.step_data('build_init', retcode=1)
  )
  yield (
      testbed.register(
          api,
          name='spec_file_is_empty',
          handler=expect_parse_error,
          build=example_build) +
      api.properties(spec_path=spec_name)  +
      api.spec.spec_loaded_ok(ExampleSpec())
  )
  yield (
      testbed.register(
          api,
          name='parse_error',
          handler=expect_parse_error,
          build=example_build) +
      api.properties(spec_path=spec_name)  +
      api.spec.spec_parse_error()
  )
  yield (
      testbed.register(
          api,
          name='spec_file_is_ok',
          handler=expect_success,
          build=example_build) +
      api.properties(spec_path=spec_name)  +
      api.spec.spec_loaded_ok(TestProtoMessage) +
      api.spec.spec_loaded_ok(TestProtoMessage, step_name='build_init (2)')
  )
  yield (
      testbed.register(
          api,
          name='subbuild',
          handler=expect_success,
          build=build_pb2.Build(
              builder=build_pb2.BuilderID(builder=example_build.builder.builder + '-subbuild'),
              input=example_build.input,
          )
      )  +
      api.properties(spec_path=spec_name)  +
      api.spec.spec_loaded_ok(TestProtoMessage) +
      api.spec.spec_loaded_ok(TestProtoMessage, step_name='build_init (2)')
  )
  # use gitiles_commit.id if project is same as spec_remote
  yield (
      testbed.register(
          api,
          name='spec_remote_change',
          handler=expect_success,
          build=build_pb2.Build(
              input=build_pb2.Build.Input(
                  gitiles_commit=common_pb2.GitilesCommit(
                      host='fuchsia.googlesource.com',
                      project='fuchsia',
                      ref='refs/heads/master',
                      id='deadbeef2',
                  )
              )
          ),
          revision='deadbeef2'
      )  +
      api.properties(spec_path=spec_name)  +
      api.spec.spec_loaded_ok(TestProtoMessage) +
      api.spec.spec_loaded_ok(TestProtoMessage, step_name='build_init (2)')
  )
  #yapf:enable
