# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/gerrit",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/step",
]


def RunSteps(api):
    gerrit_changes = api.buildbucket.build.input.gerrit_changes
    if gerrit_changes:
        api.gerrit.resolve_change(gerrit_changes[0])

    assert (
        api.gerrit.host_basename("https://fuchsia-review.googlesource.com/fuchsia")
        == "fuchsia"
    )

    assert (
        api.gerrit.host_from_remote_url("fuchsia.googlesource.com/foo")
        == "fuchsia-review.googlesource.com"
    )
    assert api.gerrit.project_from_remote_url("fuchsia.googlesource.com/foo") == "foo"

    remote = "sso://fuchsia/fuchsia/config"

    change = api.gerrit.create_change(
        "create change",
        api.gerrit.project_from_remote_url(remote),
        "hello",
        "main",
        host=api.gerrit.host_from_remote_url(remote),
        topic="some-topic",
        test_data=api.json.test_api.output({"id": "some/project~12345"}),
    ).json.output
    change_id = change["id"]

    api.gerrit.change_details(
        "get details",
        change_id,
        host="fuchsia",
        query_params=["CURRENT_REVISION", "DOWNLOAD_COMMANDS"],
        max_attempts=3,
    )

    pres = api.step.empty("link").presentation

    pres.links["12345"] = api.gerrit.change_link(12345)
    change = api.gerrit.parse_change_url(pres.links["12345"])
    assert change.host == "fuchsia-review.googlesource.com", change.host
    assert change.change == 12345, change.change
    assert change.patchset == 0, change.patchset

    pres.links["12345-2"] = api.gerrit.change_link(12345, 2)
    change = api.gerrit.parse_change_url(pres.links["12345-2"])
    assert change.host == "fuchsia-review.googlesource.com", change.host
    assert change.change == 12345, change.change
    assert change.patchset == 2, change.patchset

    pres.links["other-12345"] = api.gerrit.change_link(12345, host="other")
    change = api.gerrit.parse_change_url(pres.links["other-12345"])
    assert change.host == "other-review.googlesource.com", change.host
    assert change.change == 12345, change.change
    assert change.patchset == 0, change.patchset

    change = api.gerrit.parse_change_url("invalid-gerrit-url")
    assert change is None, change

    assert api.gerrit.is_internal_host("googleplex-private")
    assert api.gerrit.is_internal_host("foo-private")
    assert api.gerrit.is_internal_host("foo-internal")
    assert api.gerrit.is_internal_host("foo-sandbox")
    assert api.gerrit.is_internal_host("foo-restricted")
    assert api.gerrit.is_internal_host("googleplex-foo")
    assert not api.gerrit.is_internal_host("foo-googleplex-bar")
    assert not api.gerrit.is_internal_host("foo-private-bar")
    assert not api.gerrit.is_internal_host("foo-internal-bar")
    assert not api.gerrit.is_internal_host("foo-sandbox-bar")
    assert not api.gerrit.is_internal_host("foo-restricted-bar")
    assert not api.gerrit.is_internal_host("private-foo")
    assert not api.gerrit.is_internal_host("foo-googleplex")

    # Test with alternate Change-Id formats.
    api.gerrit.change_details("get details", "Iabcedef", host="fuchsia")
    api.gerrit.change_details(
        "get details", "some/project~main~Iabcedef", host="fuchsia"
    )

    api.gerrit.get_commit_message(
        "get commit message",
        change_id,
        test_data=api.json.test_api.output(
            {
                "revisions": {
                    "123456": {
                        "_number": 3,
                        "commit": {
                            "message": "Test commit message\n\nRun-All-Tests: false"
                        },
                    }
                }
            }
        ),
    )

    api.gerrit.change_query(
        "search for change",
        f"change:{change_id}+status:open",
    )

    api.gerrit.change_query(
        "search for change with query params",
        f"change:{change_id}+status:open",
        query_params=["ALL_REVISIONS"],
    )

    api.gerrit.list_change_comments("list change comments", change_id)

    api.gerrit.list_robot_comments("list robot comments", change_id)

    api.gerrit.set_review(
        "-1",
        change_id,
        host="fuchsia-review",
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

    api.gerrit.wip("wip", change_id, message="Setting Work-in-Progress.")
    api.gerrit.ready("ready", change_id, message="Setting Ready-for-Review.")

    api.gerrit.submit(
        "submit",
        change_id,
        host="https://fuchsia.googlesource.com",
    )

    api.gerrit.abandon(
        "abandon",
        change_id,
        host="https://fuchsia-review.googlesource.com",
        message="bad CL",
        notify="ALL",
    )

    api.gerrit.restore_change("restore", change_id, message="retry")

    api.gerrit.rebase("rebase", change_id)
    api.gerrit.rebase("rebase", change_id, on_behalf_of_uploader=True)

    api.gerrit.get_mergeable("get mergeable", change_id)

    api.gerrit.unsubmitted_changes_in_stack(
        "submitted together", change_id, query_params=["SUBMITTABLE"]
    )

    api.gerrit.create_branch("create branch", "project", "new-branch", "abcdef")

    api.gerrit.account_query(
        "accounts", "email:nobody@google.com", query_params=["DETAILS"]
    )

    # Test ensure_patchset_comment
    change_details = {
        "id": "project~branch~Iabcdef",
        "current_revision_number": 2,
        "messages": [
            {
                "_revision_number": 1,
                "tag": "some-tag",
                "message": "old comment",
            },
            {
                "_revision_number": 2,
                "tag": "other-tag",
                "message": "other comment",
            },
        ],
    }

    # Case 1: dry_run = True
    api.gerrit.ensure_patchset_comment(
        "ensure comment dry run",
        change_details,
        "fuchsia-review.googlesource.com",
        "my comment",
        "my-tag",
        dry_run=True,
    )

    # Case 2: dry_run = False, tag not present
    api.gerrit.ensure_patchset_comment(
        "ensure comment not present",
        change_details,
        "fuchsia-review.googlesource.com",
        "my comment",
        "my-tag",
        dry_run=False,
    )

    # Case 3: dry_run = False, tag present on current revision
    change_details_with_tag = {
        "id": "project~branch~Iabcdef",
        "current_revision_number": 2,
        "messages": [
            {
                "_revision_number": 2,
                "tag": "my-tag",
                "message": "my comment",
            },
        ],
    }
    api.gerrit.ensure_patchset_comment(
        "ensure comment present",
        change_details_with_tag,
        "fuchsia-review.googlesource.com",
        "my comment",
        "my-tag",
        dry_run=False,
    )


def GenTests(api):
    yield (
        api.test("basic", status="INFRA_FAILURE")
        + api.step_data(
            "restore",
            retcode=1,  # Cover exception handling.
        )
        + api.buildbucket.try_build(
            project="manifest",
            git_repo="https://fuchsia.googlesource.com/manifest",
        )
        + api.step_data("get details", retcode=1)
    )

    yield api.test("ci") + api.buildbucket.ci_build(
        project="manifest",
        git_repo="https://fuchsia.googlesource.com/manifest",
    )
