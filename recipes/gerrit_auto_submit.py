# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for triggering CQ+2 on changes which meet submitability criteria and have opted in via Auto-Submit+1."""

from PB.recipe_engine import result
from PB.go.chromium.org.luci.buildbucket.proto import (
    builds_service as builds_service_pb2,
)
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/gerrit",
    "fuchsia/status_check",
    "fuchsia/tree_status",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/time",
    "recipe_engine/url",
]

PROPERTIES = {
    "auto_submit_label": Property(
        kind=str,
        help="Label to trigger auto-submission",
        default="Fuchsia-Auto-Submit",
    ),
    "gerrit_host": Property(
        kind=str,
        help="Gerrit host to run against.",
        default="fuchsia-review.googlesource.com",
    ),
    "dry_run": Property(kind=bool, help="", default=False),
    "tree_status_host": Property(
        kind=str,
        help="Hostname of tree status site",
        default="fuchsia-stem-status.appspot.com",
    ),
}

MAX_ATTEMPTS = 4


def _get_change_url(host, change):
    return "https://%s/c/%s/+/%s" % (host, change["project"], change["_number"])


def get_eligible_changes(api, host, auto_submit_label):
    raw_query = (
        "is:submittable -is:wip -(label:Commit-Queue+1 OR label:Commit-Queue+2) "
        "label:{}+1"
    ).format(auto_submit_label)
    changes = api.gerrit.change_query(
        name="get changes for %s" % host,
        query_string=raw_query,
        query_params=["CURRENT_REVISION"],
        host=host,
        max_attempts=5,
    ).json.output
    # API returns None if there is no search results instead of [].
    if not changes:
        return []
    eligible_changes = []
    for change in changes:
        if change["unresolved_comment_count"]:
            continue
        change_id = api.url.unquote(change["id"])
        with api.step.nest("get details for %s" % change["_number"]) as presentation:
            presentation.links["change"] = _get_change_url(host, change)
            other_changes_info = api.gerrit.changes_submitted_together(
                "find dependent changes",
                change_id,
                query_params=["NON_VISIBLE_CHANGES"],
                host=host,
                max_attempts=5,
            ).json.output
            if (
                len(other_changes_info["changes"]) > 1
                or other_changes_info.get("non_visible_changes", 0) != 0
            ):
                continue
            change_mergeability = api.gerrit.get_mergeable(
                "get mergeable", change_id, host=host, max_attempts=5,
            ).json.output
            if not change_mergeability["mergeable"]:
                # Best-effort attempt at a trivial rebase. If it fails, that
                # means there's a true merge conflict that must be resolved
                # manually by the CL owner, so we won't try to CQ the change.
                # TODO(olivernewman) `get_eligible_changes()` shouldn't modify
                # state; refactor to do this in a post-process filtering step.
                if api.gerrit.rebase(
                    "rebase", change_id, host=host, ok_ret="any"
                ).retcode:
                    continue
            eligible_changes.append(change)
    return eligible_changes


def set_commit_queue(api, host, change):
    step = api.gerrit.set_review(
        name="%s" % change["_number"],
        change_id=api.url.unquote(change["id"]),
        labels={"Commit-Queue": 2},
        host=host,
        notify="NONE",
        ok_ret="any",
    )
    step.presentation.links["change"] = _get_change_url(host, change)
    return step.retcode == 0


def raw_result(host, changes, dry_run):
    if changes:
        contents = [
            "Submitted the following CLs{}:".format(" (dry run)" if dry_run else "")
        ]
        contents.extend(_get_change_url(host, change) for change in changes)
    else:
        contents = ["No CLs to submit."]

    return result.RawResult(
        summary_markdown="  \n".join(contents), status=common_pb2.SUCCESS,
    )


def fetch_previous_state(api):
    state = {}
    previous_runs = api.buildbucket.search(
        builds_service_pb2.BuildPredicate(builder=api.buildbucket.build.builder,),
        fields=["output.properties"],
        limit=5,
    )
    for run in previous_runs:
        try:
            previous_state = run.output.properties["state"]
        except ValueError:
            continue
        if previous_state:
            state = api.json.loads(previous_state)
            break
    return state


def filter_state(now, state):
    delete = []
    for k, v in state.items():
        if now - v["last_action_time_secs"] > 24 * 60 * 60:
            delete.append(k)
    for k in delete:
        del state[k]
    return state


def can_try_submit(now, change_state, tree_status):
    # Never seen this change before.
    if not change_state:
        return True
    elif tree_status and not tree_status.open:
        # Don't retry CQ if the tree is closed, to avoid overwhelming CQ during
        # widespread breakages.
        return False

    # Check if we attempted to submit too recently.
    if (
        now - change_state["last_action_time_secs"]
        > 2 ** change_state["attempts"] * 30 * 60
    ):
        if change_state["attempts"] < MAX_ATTEMPTS:
            return True
    return False


def submit(api, now, gerrit_host, state, changes, tree_status):
    submitted_changes = []
    for change in changes:
        current_revision = change["current_revision"]
        change_state = state.get(current_revision, {})
        if can_try_submit(now, change_state, tree_status):
            if set_commit_queue(api, gerrit_host, change):
                change_state["attempts"] = change_state.get("attempts", 0) + 1
                change_state["last_action_time_secs"] = now
                state[current_revision] = change_state
                submitted_changes.append(change)
    return submitted_changes


# TODO(nmulcahey): Add a Change class to the GerritApi to simplify this, and
# other logic in recipes.
def RunSteps(api, gerrit_host, dry_run, auto_submit_label, tree_status_host):
    tree_status = None
    if tree_status_host:
        tree_status = api.tree_status.get(tree_status_host)
    state = fetch_previous_state(api)
    changes = None
    try:
        with api.step.nest("get eligible") as presentation:
            changes = get_eligible_changes(api, gerrit_host, auto_submit_label)
            if not changes:
                presentation.step_text = "\nno eligible changes."

        if changes:
            with api.step.nest("cq") as presentation:
                if dry_run:
                    for change in [
                        _get_change_url(gerrit_host, change) for change in changes
                    ]:
                        presentation.links[change] = change
                else:
                    now = int(api.time.time())
                    # Drop all state for changes that are no longer eligible
                    # (e.g. because they've been submitted)
                    state = filter_state(now, state)
                    # Attempt to submit all the changes we found.
                    changes = submit(api, now, gerrit_host, state, changes, tree_status)
    finally:
        step = api.step("record state", [])
        step.presentation.properties["state"] = api.json.dumps(state)
    return raw_result(gerrit_host, changes, dry_run)


def GenTests(api):
    def changes_query_test_data(unresolved_comment_count=0):
        return api.step_data(
            "get eligible.get changes for fuchsia-review.googlesource.com",
            api.json.output(
                [
                    {
                        "id": "myProject~master~I8473b95934b5732ac55d26311a706c9c2bde9939",
                        "project": "myProject",
                        "branch": "master",
                        "change_id": "I8473b95934b5732ac55d26311a706c9c2bde9939",
                        "subject": 'Revert "Implementing Feature X"',
                        "status": "NEW",
                        "created": "2013-02-01 09:59:32.126000000",
                        "updated": "2013-02-21 11:16:36.775000000",
                        "_number": 3965,
                        "owner": {"name": "John Doe"},
                        "unresolved_comment_count": unresolved_comment_count,
                        "current_revision": "27cc4558b5a3d3387dd11ee2df7a117e7e581822",
                    }
                ]
            ),
        )

    def changes_submitted_together_test_data(other_change_count=0):
        return api.step_data(
            "get eligible.get details for 3965.find dependent changes",
            api.json.output(
                {
                    "changes": [
                        {
                            "id": "myProject~master~I8473b95934b5732ac55d26311a706c9c2bde994%d"
                            % n,
                        }
                        for n in range(other_change_count)
                    ],
                    "non_visible_changes": other_change_count,
                }
            ),
        )

    def mergeable_test_data(mergeable=True):
        return api.step_data(
            "get eligible.get details for 3965.get mergeable",
            api.json.output({"mergeable": mergeable,}),
        )

    def rebase_test_data(success=True):
        return api.step_data(
            "get eligible.get details for 3965.rebase", retcode=0 if success else 1,
        )

    cq_success = api.step_data("cq.3965", api.json.output({}), retcode=0)

    yield (
        api.status_check.test("default")
        + changes_query_test_data()
        + changes_submitted_together_test_data()
        + mergeable_test_data()
        + cq_success
    )
    previous_run_retryable = api.buildbucket.ci_build_message()
    previous_run_retryable.output.properties["state"] = api.json.dumps(
        {
            "27cc4558b5a3d3387dd11ee2df7a117e7e581825": {
                "last_action_time_secs": 1336913500,
                "attempts": 1,
            },
            "27cc4558b5a3d3387dd11ee2df7a117e7e581822": {
                "last_action_time_secs": 1336913700,
                "attempts": 1,
            },
        }
    )
    yield (
        api.status_check.test("state_retryable")
        + api.buildbucket.simulated_search_results(
            [api.buildbucket.ci_build_message(), previous_run_retryable,]
        )
        + changes_query_test_data()
        + changes_submitted_together_test_data()
        + mergeable_test_data()
        + cq_success
    )
    previous_run_attempts = api.buildbucket.ci_build_message()
    previous_run_attempts.output.properties["state"] = api.json.dumps(
        {
            "27cc4558b5a3d3387dd11ee2df7a117e7e581822": {
                "last_action_time_secs": 1336913700,
                "attempts": 5,
            }
        }
    )
    yield (
        api.status_check.test("state_too_many_attempts")
        + api.buildbucket.simulated_search_results(
            [api.buildbucket.ci_build_message(), previous_run_attempts,]
        )
        + changes_query_test_data()
        + changes_submitted_together_test_data()
        + mergeable_test_data()
    )

    # If the tree is closed we should wait to retry changes.
    yield (
        api.status_check.test("state_tree_closed")
        + api.buildbucket.simulated_search_results(
            [api.buildbucket.ci_build_message(), previous_run_retryable]
        )
        + api.tree_status.get("closed")
        + changes_query_test_data()
        + changes_submitted_together_test_data()
        + mergeable_test_data()
    )

    yield (
        api.status_check.test("no_changes")
        + api.step_data(
            "get eligible.get changes for fuchsia-review.googlesource.com",
            api.json.output(None),
        )
    )
    yield (
        api.status_check.test("changes_submitted_together")
        + changes_query_test_data()
        + changes_submitted_together_test_data(other_change_count=1)
    )
    yield (
        api.status_check.test("unmergeable")
        + changes_query_test_data()
        + changes_submitted_together_test_data()
        + mergeable_test_data(mergeable=False)
    )
    yield (
        api.status_check.test("unmergeable_nontrivial_merge_conflict")
        + changes_query_test_data()
        + changes_submitted_together_test_data()
        + mergeable_test_data(mergeable=False)
        + rebase_test_data(success=False)
    )

    yield (
        api.status_check.test("dry_run")
        + changes_query_test_data()
        + changes_submitted_together_test_data()
        + mergeable_test_data()
        + api.properties(dry_run=True)
    )

    yield (
        api.status_check.test("unresolved_comments")
        + changes_query_test_data(unresolved_comment_count=1)
    )
