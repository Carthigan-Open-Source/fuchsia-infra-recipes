# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime

from google.protobuf import json_format, timestamp_pb2

from PB.recipe_modules.fuchsia.gerrit_auto_submit import (
    state as state_pb,
)
from PB.recipe_modules.fuchsia.gerrit_auto_submit.tests.full import InputProperties

DEPS = [
    "fuchsia/builder_state",
    "fuchsia/gerrit_auto_submit",
    "fuchsia/tree_status",
    "recipe_engine/json",
    "recipe_engine/luci_config",
    "recipe_engine/properties",
    "recipe_engine/time",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    api.gerrit_auto_submit(
        opts=props.gerrit_auto_submit_options,
        dry_run=props.dry_run,
    )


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
      }
    }
  }
}
"""


def GenTests(api):
    now = datetime.datetime.fromisoformat("2025-01-01T12:00:00+00:00")

    def test(name, *args, **kwargs):
        return api.test(name, *args, **kwargs) + api.time.seed(now.timestamp())

    def builder_state(state: state_pb.BuilderState):
        return api.builder_state(
            json_format.MessageToDict(state, preserving_proto_field_name=True)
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
        + api.gerrit_auto_submit.change_detail_messages(
            3, time_gap=datetime.timedelta(days=1)
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cq_success()
    )

    yield (
        test("state_unmergeable")
        + api.gerrit_auto_submit.options()
        + builder_state(
            state_pb.BuilderState(
                host_states={
                    "fuchsia-review.googlesource.com": state_pb.HostState(
                        change_states={
                            "27cc4558b5a3d3387dd11ee2df7a117e7e581822": state_pb.ChangeState(
                                last_action_time=timestamp_pb2.Timestamp().FromDatetime(
                                    now - datetime.timedelta(minutes=1)
                                ),
                                submit_attempts=1,
                                unmergeable=True,
                            ),
                        },
                    )
                }
            )
        )
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.change_detail_messages(
            3, time_gap=datetime.timedelta(days=1)
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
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

    yield (
        test("state_too_many_attempts_comments")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.change_detail_messages(
            3, time_gap=datetime.timedelta(days=2)
        )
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
        + api.gerrit_auto_submit.mergeable_test_data(gerrit_host="fuchsia")
        + api.gerrit_auto_submit.mergeable_test_data(gerrit_host="test")
        + api.gerrit_auto_submit.changes_query_test_data(gerrit_host="fuchsia")
        + api.gerrit_auto_submit.changes_query_test_data(gerrit_host="test")
        + api.gerrit_auto_submit.changes_submitted_together_test_data(
            gerrit_host="fuchsia"
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data(
            gerrit_host="test"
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
