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
]

PROPERTIES = {
    'test': Property(kind=str, help='the name of the test case to run'),
}

TestProtoMessage = textpb.MessageToString(ExampleSpec(value='example_value'))


class TestBed(object):
  """A Helper class for unit testing TextProtoApiMethods"""

  def __init__(self):
    self._tests = {}

  def register(self, api, name, handler, build_input):
    self._tests[name] = {
        "handler": handler,
        "build_input": build_input,
    }
    return api.test(name) + api.properties(test=name)

  def run(self, api, name):
    test = self._tests[name]
    test['handler'](api, test['build_input'])


# Global Test bed for all cases in this example.
testbed = TestBed()


def RunSteps(api, test):
  testbed.run(api, test)


def ExpectSuccess(api, build_input):
  spec_path = api.properties['spec_path']
  message = api.textproto.load_from_build_input(build_input, spec_path,
                                                ExampleSpec)
  assert textpb.MessageToString(message) == TestProtoMessage, message


def ExpectNotFoundError(api, build_input):
  spec_path = api.properties['spec_path']
  try:
    api.textproto.load_from_build_input(build_input, spec_path, ExampleSpec)
  except api.textproto.NotFoundError:
    pass


def ExpectParseError(api, build_input):
  spec_path = api.properties['spec_path']
  try:
    api.textproto.load_from_build_input(build_input, spec_path, ExampleSpec)
  except api.textproto.ParseError:
    pass


def GenTests(api):
  resolved_try_input = build_pb2.Build.Input(
      gerrit_changes=[
          common_pb2.GerritChange(
              host='fuchsia-review.googlesource.com',
              project='project',
              change=456789,
              patchset=1,
          ),
      ],
      gitiles_commit=common_pb2.GitilesCommit(
          host='fuchsia.googlesource.com',
          project='project',
          ref='refs/heads/master',
          id='deadbeef',
      ),
  )

  resolved_ci_input = build_pb2.Build.Input(
      gitiles_commit=common_pb2.GitilesCommit(
          host='fuchsia.googlesource.com',
          project='project',
          ref='refs/heads/master',
          id='deadbeef',
      ),)

  spec_name = 'spec.cfg'
  spec_path = api.path['start_dir'].join('textproto_api', 'project', spec_name)
  read_spec_step_name = 'read [START_DIR]/textproto_api/project/' + spec_name

  def gitiles_spec_url(bi, spec_name):
    commit = bi.gitiles_commit
    return 'https://{host}/{repo}/+/{commit}/{path}'.format(
        host=commit.host,
        repo=commit.project,
        commit=commit.id,
        path=spec_name,
    )

  def gitiles_not_found_error(bi):
    url = gitiles_spec_url(bi, spec_name)
    step_name = 'fetch {}?format=TEXT'.format(url)
    return api.url.error(step_name, status_code=404)

  def gitiles_load_from_build_input(bi, data):
    url = gitiles_spec_url(bi, spec_name)
    step_name = 'fetch {}?format=TEXT'.format(url)
    return api.gitiles.fetch(step_name, data=data)

  #yapf:disable
  yield (
      testbed.register(
          api,
          name="gitiles_200",
          handler=ExpectSuccess,
          build_input=resolved_ci_input) +
      api.properties(spec_path=spec_name)  +
      gitiles_load_from_build_input(resolved_ci_input, TestProtoMessage)
  )

  yield (
      testbed.register(
          api,
          name="gitiles_404",
          handler=ExpectNotFoundError,
          build_input=resolved_ci_input) +
      api.properties(spec_path=spec_name)  +
      gitiles_not_found_error(resolved_ci_input)
  )

  yield (
      testbed.register(
          api,
          name="patchset_spec_is_missing",
          handler=ExpectNotFoundError,
          build_input=resolved_try_input) +
      api.properties(spec_path=spec_name)
  )

  yield (
      testbed.register(
          api,
          name="patchset_spec_is_ok",
          handler=ExpectSuccess,
          build_input=resolved_try_input) +
      api.properties(spec_path=spec_name) +
      api.path.exists(spec_path) +
      api.step_data(
          read_spec_step_name,
          api.file.read_text(TestProtoMessage),
      )
  )

  yield (
      testbed.register(
          api,
          name="patchset_spec_is_empty",
          handler=ExpectParseError,
          build_input=resolved_try_input) +
      api.properties(spec_path=spec_name) +
      api.path.exists(spec_path) +
      api.step_data(
          read_spec_step_name,
          api.file.read_text(''),
      )
  )

  yield (
      testbed.register(
          api,
          name="patchset_spec_is_malformed",
          handler=ExpectParseError,
          build_input=resolved_try_input) +
      api.properties(spec_path=spec_name) +
      api.path.exists(spec_path) +
      api.step_data(
          read_spec_step_name,
          api.file.read_text('this is not a textproto'),
      )
  )
  #yapf:enable
