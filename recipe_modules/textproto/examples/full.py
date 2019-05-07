# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from google.protobuf import text_format as textpb

from PB.recipe_modules.infra.textproto.examples.specs import ExampleSpec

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


class TestBed:
    """A Helper class for unit testing TextProtoApiMethods"""

    def __init__(self):
        self._tests = {}

    def register(self, api, name, handler):
        self._tests[name] = handler
        return api.test(name) + api.properties(test=name)

    def run(self, api, name):
        self._tests[name](api)


# Global Test bed for all cases in this example.
testbed = TestBed()


def RunSteps(api, test):
    testbed.run(api, test)


def ExpectSuccess(api):
    spec_path = api.properties['spec_path']
    build_input = api.buildbucket.build.input
    _, message = api.textproto.load_from_build_input(build_input, spec_path, ExampleSpec)
    assert textpb.MessageToString(message) == TestProtoMessage, message


def ExpectNotFoundError(api):
    spec_path = api.properties['spec_path']
    build_input = api.buildbucket.build.input
    try:
        api.textproto.load_from_build_input(build_input, spec_path, ExampleSpec)
    except api.textproto.NotFoundError:
        pass

def ExpectParseError(api):
    spec_path = api.properties['spec_path']
    build_input = api.buildbucket.build.input
    try:
        api.textproto.load_from_build_input(build_input, spec_path, ExampleSpec)
    except api.textproto.ParseError:
        pass


def GenTests(api):
    ci_build = api.buildbucket.ci_build_message(
        project='project',
        git_repo='https://test.googlesource.com/project',
    )
    try_build = api.buildbucket.try_build_message(
        project='project',
        git_repo='https://test.googlesource.com/project',
    )

    spec_name = 'spec.cfg'
    spec_path = api.path['start_dir'].join('textproto_api', 'project', spec_name)
    read_spec_step_name = 'read [START_DIR]/textproto_api/project/' + spec_name

    def gitiles_spec_url(build, spec_name):
        commit = build.input.gitiles_commit
        return 'https://{host}/{repo}/+/{commit}/{path}'.format(
            host=commit.host,
            repo=commit.project,
            commit=commit.id,
            path=spec_name,
        )

    def gitiles_not_found_error(build):
        url = gitiles_spec_url(build, spec_name)
        step_name = 'fetch {}?format=TEXT'.format(url)
        return api.url.error(step_name, status_code=404)

    def gitiles_load_from_build_input(build, data):
        url = gitiles_spec_url(build, spec_name)
        step_name = 'fetch {}?format=TEXT'.format(url)
        return api.gitiles.fetch(step_name, data=data)

    #yapf:disable
    yield (
        testbed.register(api, "gitiles_200", ExpectSuccess) +
        api.properties(spec_path=spec_name)  +
        api.buildbucket.build(ci_build) +
        gitiles_load_from_build_input(ci_build, TestProtoMessage)
    )

    yield (
        testbed.register(api, "gitiles_404", ExpectNotFoundError) +
        api.properties(spec_path=spec_name)  +
        api.buildbucket.build(ci_build) +
        gitiles_not_found_error(ci_build)
    )

    yield (
        testbed.register(api, "patchset_spec_is_missing", ExpectNotFoundError) +
        api.properties(spec_path=spec_name) +
        api.buildbucket.build(try_build)
    )

    yield (
        testbed.register(api, "patchset_spec_is_ok", ExpectSuccess) +
        api.properties(spec_path=spec_name) +
        api.buildbucket.build(try_build) +
        api.path.exists(spec_path) +
        api.step_data(
            read_spec_step_name,
            api.file.read_text(TestProtoMessage),
        )
    )

    yield (
        testbed.register(api, "patchset_spec_is_empty", ExpectParseError) +
        api.properties(spec_path=spec_name) +
        api.buildbucket.build(try_build) +
        api.path.exists(spec_path) +
        api.step_data(
            read_spec_step_name,
            api.file.read_text(''),
        )
    )

    yield (
        testbed.register(api, "patchset_spec_is_malformed", ExpectParseError) +
        api.properties(spec_path=spec_name) +
        api.buildbucket.build(try_build) +
        api.path.exists(spec_path) +
        api.step_data(
            read_spec_step_name,
            api.file.read_text('this is not a textproto'),
        )
    )
    #yapf:enable
