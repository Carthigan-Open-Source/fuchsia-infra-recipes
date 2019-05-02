# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from google.protobuf import text_format as textpb

from PB.recipe_modules.infra.textproto.examples.specs import ExampleSpec

from recipe_engine.recipe_api import Property

DEPS = [
    'infra/textproto',
    'infra/gitiles',
    'recipe_engine/properties',
    'recipe_engine/buildbucket',
]

PROPERTIES = {
    'test': Property(kind=str, help='the name of the test case to run'),
}

TestProtoMessage = textpb.MessageToString(ExampleSpec(value='example_value'))


class TestBed:
    """A Helper class for unit testing TextProtoApiMethods"""

    def __init__(self):
        self._tests = {}

    def register(self, api, case):
        name = case.__name__
        self._tests[name] = case
        return api.test(name) + api.properties(test=name)

    def run(self, api, name):
        self._tests[name](api)


# Global Test bed for all cases in this example.
testbed = TestBed()


def RunSteps(api, test):
    testbed.run(api, test)


def TestFetchFromGitilesCommit(api):
    spec_path = api.properties['spec_path']
    message = api.textproto.load_from_gitiles(spec_path, ExampleSpec)
    assert textpb.MessageToString(message) == TestProtoMessage, message


def TestFetchFromGerritChange(api):
    spec_path = api.properties['spec_path']
    message = api.textproto.load_from_gitiles(spec_path, ExampleSpec)
    assert textpb.MessageToString(message) == TestProtoMessage, message


def TestParseError(api):
    spec_path = api.properties['spec_path']
    try:
        message = api.textproto.load_from_gitiles(spec_path, ExampleSpec)
    except api.textproto.ParseError as ex:
        pass


def GenTests(api):

    #yapf:disable
    yield (
        testbed.register(api, TestFetchFromGitilesCommit) +
        api.properties(spec_path='spec.cfg')  +
        api.buildbucket.ci_build(
            git_repo='https://test.googlesource.com/project',
            revision='deadbeef',
        ) +
        api.gitiles.fetch(
            step_name='fetch https://test.googlesource.com/project/+/deadbeef/spec.cfg?format=TEXT',
            data=TestProtoMessage,
        )
    )
    yield (
        testbed.register(api, TestFetchFromGerritChange) +
        api.properties(spec_path='spec.cfg') +
        api.buildbucket.try_build(
            git_repo='https://test.googlesource.com/project',
            change_number=123456,
            patch_set=7,
        ) +
        api.gitiles.fetch(
            step_name='fetch https://test.googlesource.com/project/+/refs/changes/56/123456/7/spec.cfg?format=TEXT',
            data=TestProtoMessage,
        )
    )
    yield (
        testbed.register(api, TestParseError) +
        api.properties(spec_path='spec.cfg') +
        api.buildbucket.try_build(
            git_repo='https://test.googlesource.com/project',
            change_number=123456,
            patch_set=7,
        ) +
        api.gitiles.fetch(
            step_name='fetch https://test.googlesource.com/project/+/refs/changes/56/123456/7/spec.cfg?format=TEXT',
            data='this is not a test spec',
        )
    )
    #yapf:enable
