# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
import json

from google.protobuf import json_format, timestamp_pb2

from recipe_engine import post_process

from PB.go.chromium.org.luci.cv.api.v0 import run as run_pb
from PB.recipe_modules.fuchsia.gerrit_auto_submit import state as state_pb
from PB.recipe_modules.fuchsia.gerrit_auto_submit.tests.full import InputProperties

DEPS = [
    "fuchsia/builder_state",
    "fuchsia/gerrit_auto_submit",
    "fuchsia/tree_status",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/luci_config",
    "recipe_engine/properties",
    "recipe_engine/time",
]

INLINE_PROPERTIES_PROTO = """
import "recipe_modules/fuchsia/gerrit_auto_submit/options.proto";

message InputProperties {
  recipe_modules.fuchsia.gerrit_auto_submit.Options gerrit_auto_submit_options = 1;

  bool dry_run = 2;
}
"""

PROPERTIES = InputProperties


def RunSteps(api, props):
    api.gerrit_auto_submit(
        opts=props.gerrit_auto_submit_options,
        dry_run=props.dry_run,
    )


def gerrit_input_json(steps, step_name: str) -> dict:
    """Returns the JSON payload passed to the `gerrit` tool by a step."""
    cmd = steps[step_name].cmd
    return json.loads(cmd[cmd.index("-input") + 1])


def OnBehalfOfEquals(check, steps, step_name: str, account_id: str | None):
    """Checks who a `set-review` step attributes its vote to.

    `account_id` of None means the vote must be cast as the bot itself, i.e.
    against the bot's own CQ quota.
    """
    gerrit_input = gerrit_input_json(steps, step_name)
    check(gerrit_input["input"].get("on_behalf_of") == account_id)


def QueryOptionsContain(check, steps, step_name: str, option: str):
    """Checks that a `change-query` step requests a given Gerrit option."""
    gerrit_input = gerrit_input_json(steps, step_name)
    check(option in gerrit_input["params"]["o"])


MOCK_COMMIT_QUEUE_CFG = """
cq_status_host: "internal-cq-status.appspot.com"
config_groups {
  name: "project"
  gerrit {
    url: "https://project-review.googlesource.com"
    projects {
      name: "project"
      ref_regexp: "refs/heads/.+"
    }
  }
  verifiers {
    tree_status {
      tree_name: "tree"
    }
    tryjob {
      builders {
        name: "project/bucket.try/builder"
        includable_only: true
        result_visibility: COMMENT_LEVEL_RESTRICTED
        disable_reuse_footers: "Depends-On"
      }
    }
  }
}
"""


def GenTests(api):
    now = datetime.datetime.fromisoformat("2025-01-01T12:00:00+00:00")
    bot_account = "auto-submit-builder@fuchsia-infra.iam.gserviceaccount.com"

    def test(name, *args, **kwargs):
        return api.test(name, *args, **kwargs) + api.time.seed(now.timestamp())

    def builder_state(state: state_pb.BuilderState):
        return api.builder_state(
            json_format.MessageToDict(state, preserving_proto_field_name=True)
        )

    def mock_cq_cfg(prefix="cq.3965"):
        return api.luci_config.mock_config(
            project="project",
            config_name="commit-queue.cfg",
            data=MOCK_COMMIT_QUEUE_CFG,
            nesting=prefix,
        )

    previous_state_retryable = state_pb.BuilderState(
        host_states={
            "fuchsia-review.googlesource.com": state_pb.HostState(
                change_states={
                    "27cc4558b5a3d3387dd11ee2df7a117e7e581825": state_pb.ChangeState(
                        last_action_time=timestamp_pb2.Timestamp().FromDatetime(
                            now - datetime.timedelta(days=1, minutes=1)
                        ),
                        submit_attempts=1,
                    ),
                    "27cc4558b5a3d3387dd11ee2df7a117e7e581822": state_pb.ChangeState(
                        last_action_time=timestamp_pb2.Timestamp().FromDatetime(
                            now - datetime.timedelta(minutes=1)
                        ),
                        submit_attempts=1,
                    ),
                },
            )
        }
    )

    yield (
        test("state_retryable")
        + api.gerrit_auto_submit.options()
        + builder_state(previous_state_retryable)
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cq_success()
    )

    previous_state_attempts = state_pb.BuilderState(
        host_states={
            "fuchsia-review.googlesource.com": state_pb.HostState(
                change_states={
                    "27cc4558b5a3d3387dd11ee2df7a117e7e581822": state_pb.ChangeState(
                        submit_attempts=5,
                        last_action_time=timestamp_pb2.Timestamp().FromDatetime(
                            now - datetime.timedelta(minutes=1)
                        ),
                    )
                }
            )
        },
    )
    yield (
        test("state_too_many_attempts")
        + api.gerrit_auto_submit.options()
        + builder_state(previous_state_attempts)
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
    )

    # A revision can accrue submit attempts under the auto-submit label and
    # then have that label swapped for a manual CQ+2. Since state is keyed by
    # revision, the attempt counter survives, and we hit the max-attempts path
    # for a change that has no auto-submit vote to unset. This must not crash.
    yield (
        test("state_too_many_attempts_no_auto_submit_label")
        + api.gerrit_auto_submit.options()
        + builder_state(previous_state_attempts)
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            cq_setter={"email": "user@google.com"},
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "exceeded max attempts, no auto-submit vote to unset",
        )
        + api.post_process(
            post_process.DoesNotRun, "cq.3965.unset Fuchsia-Auto-Submit+1"
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # If the tree is closed we should wait to retry changes.
    yield (
        test("state_tree_closed")
        + api.gerrit_auto_submit.options()
        + builder_state(previous_state_retryable)
        + api.luci_config.mock_config(
            project="project",
            config_name="commit-queue.cfg",
            data=MOCK_COMMIT_QUEUE_CFG,
            nesting="cq.3965",
        )
        + api.tree_status.get(
            state="CLOSED",
            tree_name="fuchsia",
            prefix="cq.3965",
        )
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
    )

    yield (
        test("no_changes")
        + api.gerrit_auto_submit.options()
        + api.step_data("get eligible.get changes", api.json.output([]))
    )

    yield (
        test("changes_submitted_together")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data(
            other_change_count=1
        )
    )

    yield (
        test("unmergeable")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data(mergeable=False)
    )

    yield (
        test("unmergeable_nontrivial_merge_conflict")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data(mergeable=False)
        + api.gerrit_auto_submit.rebase_test_data(success=False)
    )

    yield (
        test("dry_run_multiple")
        + api.gerrit_auto_submit.options(
            api.gerrit_auto_submit.host_config(
                gerrit_host="fuchsia-review.googlesource.com",
            ),
            api.gerrit_auto_submit.host_config(
                gerrit_host="test-review.googlesource.com",
            ),
            max_attempts=4,
        )
        + api.properties(dry_run=True)
        + api.gerrit_auto_submit.changes_query_test_data(gerrit_host="fuchsia")
        + api.gerrit_auto_submit.mergeable_test_data(gerrit_host="fuchsia")
        + api.gerrit_auto_submit.changes_submitted_together_test_data(
            gerrit_host="fuchsia"
        )
        + api.gerrit_auto_submit.changes_query_test_data(
            gerrit_host="test", change_num=1234, revision="abcdef"
        )
        + api.gerrit_auto_submit.mergeable_test_data(
            gerrit_host="test", change_num=1234
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data(
            gerrit_host="test", change_num=1234
        )
    )

    yield (
        test("multiple_iterations")
        + api.gerrit_auto_submit.options(repeat_duration_seconds=10)
        + api.gerrit_auto_submit.changes_query_test_data(iteration=0)
        + api.gerrit_auto_submit.changes_submitted_together_test_data(iteration=0)
        + api.gerrit_auto_submit.mergeable_test_data(iteration=0)
        + api.gerrit_auto_submit.changes_query_test_data(iteration=1)
        + api.gerrit_auto_submit.changes_submitted_together_test_data(iteration=1)
        # There will be more iterations, but since we don't provide any mock
        # data the queries will not return any more changes.
    )

    recent_verified_date = (now - datetime.timedelta(hours=2)).strftime(
        "%Y-%m-%d %H:%M:%S.000000000"
    )
    expired_verified_date = (now - datetime.timedelta(hours=25)).strftime(
        "%Y-%m-%d %H:%M:%S.000000000"
    )

    yield (
        test("presubmit_verified")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_not_waiting_on_quota")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(has_runs=False)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but not waiting on quota, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_expired")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=expired_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_invalid_date")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date="invalid-date",
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # Only an exact service account match counts. An address that merely
    # contains "auto-submit" belongs to someone else.
    yield (
        test("cq_set_by_auto_submit_lookalike")
        + api.buildbucket.raw_swarming_build_message(
            task_service_account=bot_account,
        )
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            cq_setter={"email": "auto-submit@fuchsia-infra.iam.gserviceaccount.com"},
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    # Gerrit names a single `approved` account, which can be the human even
    # though the bot also voted +2. The bot must still find its own vote.
    yield (
        test("cq_set_by_auto_submit_among_voters")
        + api.buildbucket.raw_swarming_build_message(
            task_service_account=bot_account,
        )
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            extra_cq_voters=[{"_account_id": 777777, "email": bot_account}],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 already set by auto-submit, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("auto_submit_cq_matching_service_account")
        + api.buildbucket.raw_swarming_build_message(
            task_service_account="custom-bot@example.iam.gserviceaccount.com",
        )
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            cq_setter={"email": "custom-bot@example.iam.gserviceaccount.com"},
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 already set by auto-submit, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("user_cq_pending_presubmit_verified")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            cq_setter={"email": "user@google.com"},
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    yield (
        test("user_cq_not_pending_presubmit_verified")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.RUNNING)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but not waiting on quota, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("user_cq_no_runs_presubmit_verified")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(has_runs=False)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but not waiting on quota, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("user_cq_without_presubmit_verified")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=False,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("user_cq_presubmit_verified_expired")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=expired_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("user_cq_cv_search_runs_failure")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_failure()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not reach CV to check quota, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("mergeable_step_failure")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_failure()
    )

    yield (
        test("set_cq_failure")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cq_failure()
    )

    yield (
        test("custom_presubmit_verified_label")
        + api.gerrit_auto_submit.options(
            api.gerrit_auto_submit.host_config(
                presubmit_verified_label="Custom-Presubmit-Verified",
            )
        )
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            presubmit_verified_label="Custom-Presubmit-Verified",
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_trivial_patchset_reused")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev2",
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
                "rev2": {
                    "_number": 2,
                    "kind": "TRIVIAL_REBASE",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
            },
            messages=[
                {
                    "id": "msg1",
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_nontrivial_patchset_rework")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev2",
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
                "rev2": {
                    "_number": 2,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
            },
            messages=[
                {
                    "id": "msg1",
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_disable_reuse_footer_added")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev2",
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
                "rev2": {
                    "_number": 2,
                    "kind": "TRIVIAL_REBASE",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\nDepends-On: I456\n",
                    },
                },
            },
            messages=[
                {
                    "id": "msg1",
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_disable_reuse_footer_modified")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev2",
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\nDepends-On: I456\n",
                    },
                },
                "rev2": {
                    "_number": 2,
                    "kind": "TRIVIAL_REBASE",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\nDepends-On: I789\n",
                    },
                },
            },
            messages=[
                {
                    "id": "msg1",
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_unrelated_footer_changed")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev2",
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
                "rev2": {
                    "_number": 2,
                    "kind": "TRIVIAL_REBASE",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\nSome non-trailer note\nReviewed-by: someone@example.com\n",
                    },
                },
            },
            messages=[
                {
                    "id": "msg1",
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    yield (
        test("user_cq_pending_presubmit_verified_invalid_reuse")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            revision="rev2",
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            cq_setter={"email": "user@google.com"},
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
                "rev2": {
                    "_number": 2,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
            },
            messages=[
                {
                    "id": "msg1",
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_applied_patchset_from_regex")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev2",
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
                "rev2": {
                    "_number": 2,
                    "kind": "TRIVIAL_REBASE",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
            },
            messages=[
                {
                    "id": "msg1",
                    "date": "2025-01-01 12:00:00.000000000",
                    "message": "Patch Set 1: Presubmit-Verified+1",
                },
                {
                    "id": "msg0",
                    "date": "2025-01-01 12:00:00.000000000",
                    "message": "Presubmit-Verified+1",
                },
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_applied_rev_missing")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev2",
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={
                "rev2": {
                    "_number": 2,
                    "kind": "TRIVIAL_REBASE",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
            },
            messages=[
                {
                    "id": "msg1",
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_intermediate_rev_missing")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev3",
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
                "rev3": {
                    "_number": 3,
                    "kind": "TRIVIAL_REBASE",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
            },
            messages=[
                {
                    "id": "msg1",
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_latest_less_than_applied")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev1",
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {
                        "message": "Title\n\nChange-Id: I123\n",
                    },
                },
            },
            messages=[
                {
                    "id": "msg1",
                    "date": recent_verified_date,
                    "message": "Patch Set 2: Presubmit-Verified+1",
                    "_revision_number": 2,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_applied_patchset_missing")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            messages=[],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_latest_patchset_fallback")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={},
            messages=[
                {
                    "id": "msg1",
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                }
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_voter_account_id_match")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            messages=[
                {
                    "id": "msg1",
                    "author": {"_account_id": 999999},
                    "date": "2025-01-01 12:00:00.000000000",
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                },
                {
                    "id": "msg0",
                    "author": {"_account_id": 111111},
                    "date": "2024-01-01 00:00:00.000000000",
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                },
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    # Regression test for the revert of the quota bypass sweeper: a change can
    # reach the vote with neither an auto-submit label to attribute the vote to
    # nor an earned quota bypass, e.g. if the label is removed between the
    # query and the vote. Voting here would send on_behalf_of=None and make the
    # bot itself the CQ+2 author, so it must skip instead.
    yield (
        test("no_auto_submit_approver_no_bypass")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(auto_submit=False)
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "no auto-submit approver and no quota bypass, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # The eligibility query filters out Commit-Queue+1, but votes can change
    # after the query runs and Gerrit's index can be stale, so a dry run vote
    # can still show up here. A +1 is not a +2, so it must not be mistaken for
    # a user CQ vote to take over: the change goes down the normal auto-submit
    # path and the vote is attributed to the auto-submit labeler.
    yield (
        test("cq_plus_one_dry_run_ignored")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            user_cq_value=1,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(post_process.StepTextEquals, "cq.3965", "")
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(OnBehalfOfEquals, "cq.3965.set CQ+2", "125215")
        + api.post_process(post_process.DoesNotRun, "cq.3965.check CV run for 3965")
    )

    # Regression test for the revert of the quota bypass sweeper: a valid
    # Presubmit-Verified vote on an auto-submit change no longer earns a quota
    # bypass, so the bot must not even probe CV for quota state, and the vote
    # still counts against the human who set the auto-submit label.
    yield (
        test("auto_submit_presubmit_verified_charges_user_quota")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(post_process.StepTextEquals, "cq.3965", "")
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(OnBehalfOfEquals, "cq.3965.set CQ+2", "125215")
        + api.post_process(post_process.DoesNotRun, "cq.3965.check CV run for 3965")
    )

    # Gerrit records a vote the bot cast with on_behalf_of under the
    # impersonated user, with nothing pointing back at the bot. Such a vote
    # must not read as the bot's own, otherwise the change could never be
    # taken over and would stay stuck in the user's quota pool. The takeover
    # vote itself is cast as the bot, with no on_behalf_of.
    yield (
        test("cq_vote_on_behalf_of_user_not_attributed_to_bot")
        + api.buildbucket.raw_swarming_build_message(
            task_service_account=bot_account,
        )
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(OnBehalfOfEquals, "cq.3965.set CQ+2", None)
    )

    # Without DETAILED_ACCOUNTS, Gerrit returns bare `_account_id`s for label
    # voters and the bot cannot recognize its own CQ+2 vote by email.
    yield (
        test("query_requests_detailed_accounts")
        + api.gerrit_auto_submit.options()
        + api.step_data("get eligible.get changes", api.json.output([]))
        + api.post_process(
            QueryOptionsContain, "get eligible.get changes", "DETAILED_ACCOUNTS"
        )
    )

    # The query-option test pins DETAILED_ACCOUNTS, but emails can also go
    # missing at runtime if the bot loses permission to see them. Without an
    # email the bot cannot tell its own CQ+2 vote from the user's, so it must
    # skip rather than take over the same change on every sweep.
    yield (
        test("cq_voter_identity_unavailable")
        + api.buildbucket.raw_swarming_build_message(
            task_service_account=bot_account,
        )
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            detailed_accounts=False,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 voter identity unavailable, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )
