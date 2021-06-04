# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.recipe_modules.fuchsia.spec.examples.specs import ExampleSpec

from recipe_engine.config import Enum
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/spec",
    "recipe_engine/file",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
]

PROPERTIES = {
    "expected_revision": Property(
        kind=str, help="the test revision that should be fetched", default=None
    ),
    "expected_result": Property(
        kind=Enum("success", "not_found", "parse_error"),
        help="the expected result of trying to fetch the spec",
        default="success",
    ),
}

TestProtoMessage = ExampleSpec(value="example_value")


def RunSteps(api, expected_revision, expected_result):
    if expected_result == "success":
        expect_success(api, expected_revision)
    elif expected_result == "not_found":
        expect_not_found_error(api)
    elif expected_result == "parse_error":
        expect_parse_error(api)
    else:  # pragma: no cover
        raise Exception("invalid expected result %s" % expected_result)


def expect_success(api, expected_revision=None):
    message, revision = api.spec.get_spec_revision(
        spec_remote="https://fuchsia.googlesource.com/fuchsia",
        spec_dir="specs",
        Type=ExampleSpec,
    )
    assert message == TestProtoMessage, message
    expected_revision = expected_revision or "deadbeef"
    assert revision == expected_revision, "actual rev:%s, expected:%s" % (
        revision,
        expected_revision,
    )
    message2, _ = api.spec.get_spec_revision(
        spec_remote="https://fuchsia.googlesource.com/fuchsia",
        spec_dir="specs",
        Type=ExampleSpec,
        spec_revision=revision,
    )
    assert message2 == message


def expect_not_found_error(api):
    _expect_exception(api, api.file.Error)


def expect_parse_error(api):
    _expect_exception(api, api.spec.ParseError)


def _expect_exception(api, exception_type):
    try:
        api.spec.get_spec_revision(
            spec_remote="https://fuchsia.googlesource.com/fuchsia",
            spec_dir="specs",
            Type=ExampleSpec,
        )
    except exception_type:
        pass
    else:  # pragma: no cover
        assert False, "loading spec should have raised %r" % exception_type


def GenTests(api):
    yield (
        api.buildbucket_util.test("spec_file_not_found", repo="project")
        + api.properties(expected_result="not_found")
        + api.spec.spec_not_found()
    )

    yield (
        api.buildbucket_util.test("fatal_error", repo="project", status="infra_failure")
        + api.step_data("read spec", retcode=1)
    )

    yield (
        api.buildbucket_util.test("spec_file_is_empty", repo="project")
        + api.properties(expected_result="parse_error")
        + api.spec.spec_loaded_ok(ExampleSpec())
    )

    yield (
        api.buildbucket_util.test("parse_error", repo="project")
        + api.properties(expected_result="parse_error")
        + api.spec.spec_parse_error()
    )

    yield (
        api.buildbucket_util.test("spec_file_is_ok", repo="project")
        + api.spec.spec_loaded_ok(TestProtoMessage)
        + api.spec.spec_loaded_ok(TestProtoMessage, step_name="read spec (2)")
    )

    yield (
        api.buildbucket_util.test("subbuild", builder="foo-subbuild", repo="project")
        + api.spec.spec_loaded_ok(TestProtoMessage)
        + api.spec.spec_loaded_ok(TestProtoMessage, step_name="read spec (2)")
    )

    # use gitiles_commit.id if project is same as spec_remote
    yield (
        api.buildbucket_util.test(
            "spec_remote_change", builder="foo-subbuild", revision="deadbeef2"
        )
        + api.properties(expected_revision="deadbeef2")
        + api.step_data("git rev-parse", stdout=api.raw_io.output("deadbeef2"))
        + api.spec.spec_loaded_ok(TestProtoMessage)
        + api.spec.spec_loaded_ok(TestProtoMessage, step_name="read spec (2)")
    )

    yield (
        api.buildbucket_util.test(
            "non_spec_repo_non_main_branch", repo="project", git_ref="some-other-branch"
        )
        + api.spec.spec_loaded_ok(TestProtoMessage)
        + api.spec.spec_loaded_ok(TestProtoMessage, step_name="read spec (2)")
    )

    yield (
        api.buildbucket_util.test("cq", tryjob=True)
        + api.spec.spec_loaded_ok(TestProtoMessage)
        + api.spec.spec_loaded_ok(TestProtoMessage, step_name="read spec (2)")
    )

    yield (
        api.buildbucket_util.test("cq_rebase_failure", tryjob=True, status="failure")
        + api.step_data("git rebase", retcode=1)
    )
