# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/gerrit",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
]


def RunSteps(api):
    # Create a change.
    change = api.gerrit.create_change(
        "create change",
        "fuchsia/config",
        "hello",
        "master",
        host=api.gerrit.host_from_remote_url("sso://fuchsia/manifest"),
        topic="some-topic",
        test_data=api.json.test_api.output({"id": "some id"}),
    ).json.output
    change_id = change["id"]

    # Get change details.
    api.gerrit.change_details("get details", change_id)

    # Change details can override the Gerrit host.
    api.gerrit.change_details(
        name="get details", change_id=change_id,
    )

    # Get change details with specific query parameters.
    api.gerrit.change_details(
        name="get details",
        change_id=change_id,
        query_params=["CURRENT_REVISION", "DOWNLOAD_COMMANDS"],
    )

    api.gerrit.change_query(
        "search for change",
        "change:%s+status:open" % change_id,
        query_params=["ALL_REVISIONS"],
    )

    # Set review.
    api.gerrit.set_review(
        "-1",
        change_id,
        labels={"Code-Review": -1},
        message="set review",
        reviewers=["test@example.com"],
        ccs=["test2@example.com"],
        notify="ALL",
    )

    # Submit.
    api.gerrit.submit(
        "submit", change_id,
    )

    # Abandon.
    api.gerrit.abandon("abandon", change_id, message="bad CL")

    # Restore.
    api.gerrit.restore_change("restore", change_id, message="retry")

    # Get Mergeable.
    api.gerrit.get_mergeable("get mergeable", change_id)

    # Changes Submitted Together.
    api.gerrit.changes_submitted_together(
        "submitted together", change_id, query_params=["SUBMITTABLE"]
    )


def GenTests(api):
    yield api.test("basic") + api.step_data(
        "restore", retcode=1
    ) + api.buildbucket.try_build(
        project="manifest", git_repo="https://fuchsia.googlesource.com/manifest",
    )

    yield api.test("ci") + api.buildbucket.ci_build(
        project="manifest", git_repo="https://fuchsia.googlesource.com/manifest",
    )
