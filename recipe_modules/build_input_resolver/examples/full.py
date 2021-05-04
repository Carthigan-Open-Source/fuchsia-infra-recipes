# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import copy
import difflib

from google.protobuf import text_format as textpb
from google.protobuf import json_format as jsonpb

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/build_input_resolver",
    "fuchsia/git",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/properties",
]

PROPERTIES = {
    "expected_resolved_commit": Property(
        kind=dict, help="The expected resolved GitilesCommit in JSON format"
    ),
}


def RunSteps(api, expected_resolved_commit):
    expected_resolved_commit = jsonpb.ParseDict(
        expected_resolved_commit, message=common_pb2.GitilesCommit()
    )

    build_input = api.buildbucket.build.input
    original_gerrit_changes = copy.deepcopy(build_input.gerrit_changes)

    api.build_input_resolver.resolve(
        default_project_url="https://fuchsia.googlesource.com/fuchsia"
    )

    actual = build_input
    expected = build_pb2.Build.Input(
        gitiles_commit=expected_resolved_commit,
        # build_input_resolver should not touch the input gerrit changes.
        gerrit_changes=original_gerrit_changes,
    )
    d = diff(expected, actual)
    assert not d, "Resolved build input differs from expected:\n%s" % d


def diff(expected, actual):
    """Returns a git-style diff between two messages' text protos."""

    def textpb_lines(message):
        return textpb.MessageToString(message).splitlines()

    diff_lines = difflib.unified_diff(
        textpb_lines(expected), textpb_lines(actual), fromfile="want", tofile="got"
    )
    return "\n".join(l.rstrip() for l in diff_lines)


def GenTests(api):
    def should_resolve_to(expected_resolved_commit):
        """Asserts that a test's build input is resolved to the given GitilesCommit."""
        return api.properties(expected_resolved_commit=expected_resolved_commit)

    yield (
        api.status_check.test("single_gerrit_change")
        + api.git.get_remote_branch_head(
            "resolve base commit.git ls-remote", "deadbeef"
        )
        + api.buildbucket.try_build(
            git_repo="https://fuchsia-review.googlesource.com/fuchsia",
            change_number=456789,
            patch_set=1,
        )
        + should_resolve_to(
            common_pb2.GitilesCommit(
                host="fuchsia.googlesource.com",
                project="fuchsia",
                ref="refs/heads/main",
                id="deadbeef",
            ),
        )
    )

    yield (
        api.status_check.test("non_main_gerrit_change")
        + api.git.get_remote_branch_head(
            "resolve base commit.git ls-remote", "deadbeef"
        )
        + api.build_input_resolver.set_gerrit_branch("non-main-branch")
        + api.buildbucket.try_build(
            git_repo="https://fuchsia-review.googlesource.com/fuchsia",
            change_number=456789,
            patch_set=1,
        )
        + should_resolve_to(
            common_pb2.GitilesCommit(
                host="fuchsia.googlesource.com",
                project="fuchsia",
                ref="refs/heads/non-main-branch",
                id="deadbeef",
            ),
        )
    )

    yield (
        api.status_check.test("single_resolved_gitiles_commit")
        + api.buildbucket.ci_build(
            git_repo="https://fuchsia.googlesource.com/fuchsia",
            revision="deadbeef",
            git_ref="refs/heads/feature",
        )
        + should_resolve_to(
            common_pb2.GitilesCommit(
                host="fuchsia.googlesource.com",
                project="fuchsia",
                ref="refs/heads/feature",
                id="deadbeef",
            ),
        )
    )

    yield (
        api.status_check.test("single_unresolved_gitiles_commit")
        + api.buildbucket.ci_build(
            git_repo="https://fuchsia.googlesource.com/fuchsia",
            git_ref="refs/heads/main",
            # Unresolved "HEAD" should be resolved to a specific commit hash.
            revision="HEAD",
        )
        + api.git.get_remote_branch_head("resolve base commit.git ls-remote", "abcdefg")
        + should_resolve_to(
            common_pb2.GitilesCommit(
                host="fuchsia.googlesource.com",
                project="fuchsia",
                ref="refs/heads/main",
                id="abcdefg",
            ),
        )
    )

    yield (
        api.status_check.test("empty_build_input")
        + api.buildbucket.build(build_pb2.Build(input=build_pb2.Build.Input()))
        + api.git.get_remote_branch_head("resolve base commit.git ls-remote", "abcdefg")
        + should_resolve_to(
            common_pb2.GitilesCommit(
                host="fuchsia.googlesource.com",
                project="fuchsia",
                ref="refs/heads/main",
                id="abcdefg",
            ),
        )
    )
