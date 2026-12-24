# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import gerrit as gerrit_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit: gerrit_module.API
    json: json_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API


def RunSteps(api: DEPS) -> None:
    remote = "sso://fuchsia/fuchsia/config"
    project = api.gerrit.project_from_remote_url(remote)
    host = api.gerrit.host_from_remote_url(remote)

    json_test_api = cast(recipe_test_api.RecipeTestApi, api.json.test_api)

    # 1. Create a change
    change_step = api.gerrit.create_change(
        "create change",
        project,
        "hello",
        "main",
        host=host,
        topic="some-topic",
        test_data=json_test_api.output({"id": "some/project~12345"}),
    )
    change_id = change_step.json.output["id"]
    assert change_id == "some/project~12345"

    # 2. Get change details
    api.gerrit.change_details(
        "get details",
        change_id,
        host=host,
        query_params=["CURRENT_REVISION", "DOWNLOAD_COMMANDS"],
    )

    # 3. Get details with alternate Change-Id formats
    api.gerrit.change_details("get details by I-number", "Iabcedef", host=host)
    api.gerrit.change_details(
        "get details by full ID", "some/project~main~Iabcedef", host=host
    )

    # 4. Get commit message and verify parsing
    commit_msg = api.gerrit.get_commit_message(
        "get commit message",
        change_id,
        test_data=json_test_api.output(
            {
                "current_revision": "123456",
                "revisions": {
                    "123456": {
                        "_number": 3,
                        "commit": {
                            "message": "Test commit message\n\nRun-All-Tests: false"
                        },
                    }
                },
            }
        ),
    )
    assert commit_msg == "Test commit message\n\nRun-All-Tests: false"

    # 5. Query changes
    api.gerrit.change_query(
        "search for change",
        f"change:{change_id}+status:open",
    )
    api.gerrit.change_query(
        "search for change with query params",
        f"change:{change_id}+status:open",
        query_params=["ALL_REVISIONS"],
    )

    # 6. List comments
    api.gerrit.list_change_comments("list change comments", change_id)
    api.gerrit.list_robot_comments("list robot comments", change_id)

    # 7. Set review (comprehensive payload)
    api.gerrit.set_review(
        "set review -1",
        change_id,
        host=host,
        labels={"Code-Review": -1},
        message="set review",
        reviewers=["test@example.com"],
        ccs=["test2@example.com"],
        notify="ALL",
        on_behalf_of="12345",
        patchset_level_comment={
            "message": "test comment",
            "unresolved": True,
        },
        robot_comments={
            "src/foo.py": [{"message": "I am a robot"}],
        },
        ignore_automatic_attention_set_rules=True,
    )

    # 8. Work-in-Progress and Ready-for-Review
    api.gerrit.wip("wip", change_id, message="Setting Work-in-Progress.")
    api.gerrit.ready("ready", change_id, message="Setting Ready-for-Review.")

    # 9. Submit, Abandon, Restore, Rebase
    api.gerrit.submit("submit", change_id, host=host)
    api.gerrit.abandon(
        "abandon",
        change_id,
        host=host,
        message="bad CL",
        notify="ALL",
    )
    api.gerrit.restore_change("restore", change_id, message="retry")
    api.gerrit.rebase("rebase", change_id)
    api.gerrit.rebase("rebase with uploader", change_id, on_behalf_of_uploader=True)

    # 10. Mergeable and Submitted Together queries
    api.gerrit.get_mergeable("get mergeable", change_id)
    api.gerrit.unsubmitted_changes_in_stack(
        "submitted together", change_id, query_params=["SUBMITTABLE"]
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.buildbucket.try_build(
            project="manifest",
            git_repo="https://fuchsia.googlesource.com/manifest",
        )
        + api.post_check(post_process.MustRun, "create change")
        + api.post_check(post_process.MustRun, "get details")
        + api.post_check(post_process.MustRun, "get details by I-number")
        + api.post_check(post_process.MustRun, "get details by full ID")
        + api.post_check(post_process.MustRun, "get commit message")
        + api.post_check(post_process.MustRun, "search for change")
        + api.post_check(post_process.MustRun, "search for change with query params")
        + api.post_check(post_process.MustRun, "list change comments")
        + api.post_check(post_process.MustRun, "list robot comments")
        + api.post_check(post_process.MustRun, "set review -1")
        + api.post_check(post_process.MustRun, "wip")
        + api.post_check(post_process.MustRun, "ready")
        + api.post_check(post_process.MustRun, "submit")
        + api.post_check(post_process.MustRun, "abandon")
        + api.post_check(post_process.MustRun, "restore")
        + api.post_check(post_process.MustRun, "rebase")
        + api.post_check(post_process.MustRun, "rebase with uploader")
        + api.post_check(post_process.MustRun, "get mergeable")
        + api.post_check(post_process.MustRun, "submitted together")
        + api.post_process(post_process.DropExpectation)
    )
