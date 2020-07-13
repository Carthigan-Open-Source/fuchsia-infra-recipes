# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/gerrit",
    "recipe_engine/json",
]


def RunSteps(api):
    try:
        api.gerrit.host = "fuchsia"
    except ValueError:
        pass

    api.gerrit.host = "https://fuchsia-review.googlesource.com"
    assert api.gerrit.host == "https://fuchsia-review.googlesource.com"

    # Create a change.
    change = api.gerrit.create_change(
        "create change",
        "fuchsia/config",
        "hello",
        "master",
        topic="some-topic",
        test_data=api.json.test_api.output({"id": "some id"}),
    ).json.output
    change_id = change["id"]

    # Get change details.
    api.gerrit.change_details("get details", change_id)

    # Change details can override the Gerrit host.
    api.gerrit.change_details(
        name="get details",
        change_id=change_id,
        gerrit_host="https://chromium-review.googlesource.com",
    )

    # Get change details with specific query parameters.
    api.gerrit.change_details(
        name="get details",
        change_id=change_id,
        query_params=["CURRENT_REVISION", "DOWNLOAD_COMMANDS"],
    )

    api.gerrit.change_query(
        "search for change", {"change": change_id, "status": "open"}
    )

    # Set review.
    api.gerrit.set_review(
        "-1",
        change_id,
        labels={"Code-Review": -1},
        message="set review",
        reviewers=["test@example.com"],
        ccs=["test2@example.com"],
    )

    # Submit.
    api.gerrit.submit(
        "submit", change_id,
    )

    # Abandon.
    api.gerrit.abandon("abandon", change_id, message="bad CL")

    # Restore.
    api.gerrit.restore_change("restore", change_id, message="retry")


def GenTests(api):
    yield api.test("basic") + api.step_data("restore", retcode=1)
