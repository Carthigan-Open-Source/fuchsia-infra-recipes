# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    git_roll_util as git_roll_util_module,
    gitiles as gitiles_module,
    roll_commit_message as roll_commit_message_module,
)
from RECIPE_MODULES.recipe_engine import step as step_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    git_roll_util: git_roll_util_module.API
    roll_commit_message: roll_commit_message_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    gitiles: gitiles_module.TEST_API


def RunSteps(api: DEPS) -> None:
    project_remote = "../test_repo"
    base_remote = "http://foobaz.googlesource.com/root_repo"

    roll = api.git_roll_util.get_roll(
        repo_url=api.git_roll_util.normalize_remote(project_remote, base_remote),
        repo_short_name="foobar",
        old_rev="456",
        new_rev="123",
    )

    author = api.git_roll_util.get_author_override(roll)
    if author:
        pres = api.step.empty("author override").presentation
        pres.properties["name"] = author["name"]
        pres.properties["email"] = author["email"]

    message = api.roll_commit_message.format(
        roll,
        commit_divider="test comment",
        send_comment=True,
    )
    pres = api.step.empty("commit message").presentation
    pres.logs["commit message"] = message
    pres.properties["rolls"] = [roll.output_property()]

    api.git_roll_util.resolve_new_revision("test_repo", "123")


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    DEFAULT_NEW_REV = "fc4dc762688d2263b254208f444f5c0a4b91bc07"
    GERRIT_LOOKUP_RE = r".*\.change details for .*"

    def test(name: str, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        kwargs.setdefault("revision", DEFAULT_NEW_REV)
        return api.buildbucket_util.test(name, *args, **kwargs)

    # A multi-commit roll looks up each commit's Gerrit change and links to it.
    yield (
        test("basic")
        + api.gitiles.log("log foobar", "A", add_change_id=True)
        + api.post_process(
            post_process.MustRunRE, GERRIT_LOOKUP_RE, at_least=3, at_most=3
        )
        + api.post_process(
            post_process.LogContains,
            "commit message",
            "commit message",
            [
                "[roll] Roll foobar 255c632..3e30158 (3 commits)",
                "3e30158:https://foobaz-review.googlesource.com/c/test_repo/+/12345 fake A msg 0",
                "Rolled-Repo: http://foobaz.googlesource.com/test_repo",
                "Rolled-Commits: 255c6325c4c654..3e30158f2a7cac",
            ],
        )
        + api.post_process(
            post_process.PropertyEquals,
            "rolls",
            [
                {
                    "name": "foobar",
                    "new": "3e30158f2a7caccb7a9f6632a60011e7a44e1e5c",
                    "old": "255c6325c4c654e17e6b35142e3912c86f1718f2",
                    "remote": "http://foobaz.googlesource.com/test_repo",
                }
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("retry_on_failure")
        + api.step_data("log foobar", retcode=1)
        + api.gitiles.log("log foobar (2)", "A", add_change_id=True)
        + api.post_process(post_process.MustRun, "log foobar (2)")
        + api.post_process(post_process.DropExpectation)
    )

    # Test a successful single-commit roll.
    yield (
        test("single_commit")
        + api.gitiles.log(
            "log foobar",
            "A",
            n=1,
            add_change_id=True,
            extra_footers={
                "Reviewed-by": "reviewer@foo.com",
                "Reviewed-on": "https://fuchsia-review.googlesource.com/c/fuchsia/+/1234",
                "Tested-by": "tester@foo.com",
                "Signed-off-by": "signer@foo.com",
                "CC": "watcher@foo.com",
                "Commit-Queue": "committer@foo.com",
                "Cr-Commit-Position": "refs/heads/main@{#123}",
                "Foo-Auto-Submit": "committer@foo.com",
                "Testability-Review": "reviewer@foo.com",
                "API-Review": "reviewer@foo.com",
                # Filtered case-insensitively.
                "Tag": "foo",
                "CONV": "bar",
                "Bug": "12345",
                "Fixed": "12345",
                "Fix": "12345678",
                "Issue": "12345678",
                # Should not be escaped since it's not a bug footer.
                "Fixture": "foo",
                # This line should be handled as if it's part of the quoted
                # original commit message for a (double) revert/reland.
                "> > Fixed": "456",
            },
        )
        + api.post_process(post_process.MustRun, "author override")
        + api.post_process(post_process.PropertyEquals, "name", "Fake A")
        + api.post_process(
            post_process.PropertyEquals,
            "email",
            "fake_A@fuchsia.infra.roller.fake_0.email.com",
        )
        + api.post_process(
            post_process.LogContains,
            "commit message",
            "commit message",
            [
                "[roll] Roll foobar fake A msg 0\n",
                "\nOriginal-Bug: 12345\n",
                "\nOriginal-Fixed: 12345\n",
                "\nOriginal-Fix: 12345678\n",
                "\nOriginal-Issue: 12345678\n",
                "\n> > Original-Fixed: 456\n",
                "\nOriginal-Reviewed-on: https://fuchsia-review.googlesource.com/c/fuchsia/+/1234\n",
                "\nFixture: foo\n",
                "\nOriginal-Revision: 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c\n",
            ],
        )
        + api.post_process(
            post_process.LogDoesNotContain,
            "commit message",
            "commit message",
            [
                # Escaped footers must not also appear unescaped.
                "\nBug:",
                "\nFixed:",
                "\nFix:",
                "\nIssue:",
                "\n> > Fixed:",
                "\nReviewed-on:",
                # Filtered footers.
                "API-Review:",
                "CC:",
                "CONV:",
                "Change-Id:",
                "Commit-Queue:",
                "Cr-Commit-Position:",
                "Foo-Auto-Submit:",
                "Reviewed-by:",
                "Signed-off-by:",
                "Tag:",
                "Testability-Review:",
                "Tested-by:",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # With 100 or more commits, link to gitiles instead of looking up Gerrit
    # change numbers.
    yield (
        test("many")
        + api.gitiles.log("log foobar", "A", add_change_id=True, n=150)
        + api.post_process(post_process.DoesNotRunRE, GERRIT_LOOKUP_RE)
        + api.post_process(
            post_process.LogContains,
            "commit message",
            "commit message",
            [
                "(150 commits)",
                "3e30158:https://foobaz.googlesource.com/test_repo/+/3e30158f2a7caccb7a9f6632a60011e7a44e1e5c fake A msg 0",
            ],
        )
        + api.post_process(
            post_process.LogDoesNotContain,
            "commit message",
            "commit message",
            ["review.googlesource.com"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # If the currently pinned revision and HEAD are not equal, but the gitiles
    # log between them is empty, that probably means that the currently pinned
    # revision is actually *ahead* of HEAD, according to `gitiles log`. This
    # sometimes happens, possibly due to GoB synchronization issues, and we
    # should fail instead of rolling backwards.
    yield (
        test("backwards_roll", revision="oldhash", status="INFRA_FAILURE")
        + api.gitiles.log("log foobar", "A", n=0)
        + api.post_process(post_process.MustRun, "detected backwards roll")
        + api.post_process(post_process.DoesNotRun, "commit message")
        + api.post_process(post_process.DropExpectation)
    )

    # The roller should not break if the committer email is invalid.
    yield (
        test("single_commit_invalid_email")
        + api.gitiles.log(
            "log foobar",
            "A",
            n=1,
            # Email is invalid - contains multiple @ signs.
            committer_email="invalid@invalid@invalid.com",
            add_change_id=True,
        )
        + api.post_process(post_process.DoesNotRun, "author override")
        + api.post_process(post_process.DropExpectation)
    )

    # The roller should use the default SA instead of a mangled form of the
    # service account email.
    yield (
        test("single_commit_service_account")
        + api.gitiles.log(
            "log foobar",
            "A",
            n=1,
            committer_email="robot@fuchsia-infra.gserviceaccount.com",
            add_change_id=True,
        )
        + api.post_process(post_process.DoesNotRun, "author override")
        + api.post_process(post_process.DropExpectation)
    )
