# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
import itertools
import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from google.protobuf import json_format, timestamp_pb2

from recipe_engine import post_process, post_process_inputs, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.cv.api.v0 import run as run_pb, tryjob as tryjob_pb
from PB.recipe_modules.fuchsia.gerrit_auto_submit import state as state_pb
from PB.recipe_modules.fuchsia.gerrit_auto_submit.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import (
    builder_state as builder_state_module,
    gerrit_auto_submit as gerrit_auto_submit_module,
    tree_status as tree_status_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    luci_config as luci_config_module,
    properties as properties_module,
    raw_io as raw_io_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit_auto_submit: gerrit_auto_submit_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    builder_state: builder_state_module.TEST_API
    gerrit_auto_submit: gerrit_auto_submit_module.TEST_API
    json: json_module.TEST_API
    luci_config: luci_config_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    time: time_module.TEST_API
    tree_status: tree_status_module.TEST_API


INLINE_PROPERTIES_PROTO = """
import "recipe_modules/fuchsia/gerrit_auto_submit/options.proto";

message InputProperties {
  recipe_modules.fuchsia.gerrit_auto_submit.Options gerrit_auto_submit_options = 1;

  bool dry_run = 2;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    api.gerrit_auto_submit(
        opts=props.gerrit_auto_submit_options,
        dry_run=props.dry_run,
    )


def gerrit_input_json(steps: post_process.StepODict, step_name: str) -> dict:
    """Returns the JSON payload passed to the `gerrit` tool by a step."""
    step = steps[step_name]
    assert isinstance(step, post_process_inputs.Step)
    cmd = step.cmd
    return json.loads(cmd[cmd.index("-input") + 1])


def OnBehalfOfEquals(
    check: Callable[..., bool],
    steps: post_process.StepODict,
    step_name: str,
    account_id: str | None,
) -> None:
    """Checks who a `set-review` step attributes its vote to.

    `account_id` of None means the vote must be cast as the bot itself, i.e.
    against the bot's own CQ quota.
    """
    gerrit_input = gerrit_input_json(steps, step_name)
    check(gerrit_input["input"].get("on_behalf_of") == account_id)


def RevisionIdEquals(
    check: Callable[..., bool],
    steps: post_process.StepODict,
    step_name: str,
    revision_id: str,
) -> None:
    """Checks which `revision_id` a Gerrit step targets."""
    gerrit_input = gerrit_input_json(steps, step_name)
    check(gerrit_input.get("revision_id") == revision_id)


def QueryOptionsContain(
    check: Callable[..., bool],
    steps: post_process.StepODict,
    step_name: str,
    option: str,
) -> None:
    """Checks that a `change-query` step requests a given Gerrit option."""
    gerrit_input = gerrit_input_json(steps, step_name)
    check(option in gerrit_input["params"]["o"])


# The revision `changes_query_test_data` reports as current by default.
DEFAULT_REVISION = "27cc4558b5a3d3387dd11ee2df7a117e7e581822"


def recorded_state(steps: post_process.StepODict) -> dict:
    """Returns the persisted JSON state from the `record state` step."""
    step = steps["record state"]
    assert isinstance(step, post_process_inputs.Step)
    return json.loads(step.output_properties["state"])


def QuotaBypassAttempted(
    check: Callable[..., bool],
    steps: post_process.StepODict,
    revision: str,
    expected: bool,
) -> None:
    """Checks the quota-bypass flag persisted for a revision.

    The flag is one-shot per revision, so a change that was blocked before
    voting must not have spent it.
    """
    state = recorded_state(steps)
    change_state = state["host_states"]["fuchsia-review.googlesource.com"][
        "change_states"
    ][revision]
    check(change_state.get("quota_bypass_attempted", False) == expected)


def SubmitAttemptsEquals(
    check: Callable[..., bool],
    steps: post_process.StepODict,
    revision: str,
    expected: int,
) -> None:
    """Checks the attempt counter persisted for a revision.

    A vote that failed still has to count, otherwise the backoff stays switched
    off and the vote is retried on every iteration.
    """
    state = recorded_state(steps)
    change_state = state["host_states"]["fuchsia-review.googlesource.com"][
        "change_states"
    ][revision]
    check(change_state.get("submit_attempts", 0) == expected)


def RevisionAbsentFromState(
    check: Callable[..., bool],
    steps: post_process.StepODict,
    revision: str,
) -> None:
    """Checks that no persisted state entry remains for a revision."""
    state = recorded_state(steps)
    change_states = state["host_states"]["fuchsia-review.googlesource.com"].get(
        "change_states", {}
    )
    check(revision not in change_states)


def ReviewMessageContains(
    check: Callable[..., bool],
    steps: post_process.StepODict,
    step_name: str,
    substring: str,
) -> None:
    """Checks that a `set-review` step posts a message containing `substring`."""
    gerrit_input = gerrit_input_json(steps, step_name)
    check(substring in gerrit_input["input"]["message"])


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


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    now = datetime.datetime.fromisoformat("2025-01-01T12:00:00+00:00")
    bot_account = "auto-submit-builder@fuchsia-infra.iam.gserviceaccount.com"

    def test(name: str, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        return api.test(name, *args, **kwargs) + api.time.seed(now.timestamp())

    def builder_state(state: state_pb.BuilderState) -> recipe_test_api.TestData:
        return api.builder_state(
            json_format.MessageToDict(state, preserving_proto_field_name=True)
        )

    def mock_cq_cfg(prefix: str = "cq.3965") -> recipe_test_api.TestData:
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
        + api.gerrit_auto_submit.rebase_test_data()
    )

    yield (
        test("unmergeable_nontrivial_merge_conflict")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data(mergeable=False)
        + api.gerrit_auto_submit.rebase_test_data(success=False)
        + api.post_process(post_process.DoesNotRun, "cq.3965.match-config")
    )

    # A rebase by auto-submit creates a new patchset. Its retry state must be
    # copied from the rebased revision, otherwise the next iteration would
    # treat the new patchset as a fresh change and skip the backoff, the
    # closed-tree check and max_attempts. The old revision's entry is kept too
    # in case the next iteration reads a stale Gerrit index.
    rebased_revision = "27cc4558b5a3d3387dd11ee2df7a117e7e589999"
    yield (
        test("unmergeable_trivial_rebase_carries_over_state")
        + api.gerrit_auto_submit.options(repeat_duration_seconds=40)
        + api.gerrit_auto_submit.changes_query_test_data(iteration=0)
        + api.gerrit_auto_submit.changes_submitted_together_test_data(iteration=0)
        + api.gerrit_auto_submit.mergeable_test_data(iteration=0, mergeable=False)
        + api.gerrit_auto_submit.rebase_test_data(
            iteration=0, new_revision=rebased_revision, new_patchset=2
        )
        + api.gerrit_auto_submit.cq_success(iteration=0)
        + api.gerrit_auto_submit.changes_query_test_data(
            iteration=1, revision=rebased_revision
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data(iteration=1)
        + api.post_process(post_process.MustRun, "0.cq.3965.set CQ+2")
        + api.post_process(RevisionIdEquals, "0.cq.3965.set CQ+2", rebased_revision)
        + api.post_process(
            post_process.MustRun,
            "1.cq.3965.last attempt too recent, do not submit",
        )
        + api.post_process(post_process.DoesNotRun, "1.cq.3965.set CQ+2")
        + api.post_process(SubmitAttemptsEquals, rebased_revision, 1)
        + api.post_process(SubmitAttemptsEquals, DEFAULT_REVISION, 1)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("unmergeable_trivial_rebase_stale_index")
        + api.gerrit_auto_submit.options(repeat_duration_seconds=40)
        + builder_state(previous_state_retryable)
        + api.luci_config.mock_config(
            project="project",
            config_name="commit-queue.cfg",
            data=MOCK_COMMIT_QUEUE_CFG,
            nesting="0.cq.3965",
        )
        + api.tree_status.get(
            state="CLOSED",
            tree_name="fuchsia",
            prefix="0.cq.3965",
        )
        + api.gerrit_auto_submit.changes_query_test_data(iteration=0)
        + api.gerrit_auto_submit.changes_submitted_together_test_data(iteration=0)
        + api.gerrit_auto_submit.mergeable_test_data(iteration=0, mergeable=False)
        + api.gerrit_auto_submit.rebase_test_data(
            iteration=0, new_revision=rebased_revision, new_patchset=2
        )
        # Iteration 1's query hits a stale Gerrit index and still reports
        # DEFAULT_REVISION, while the tree reopens so a vote happens on
        # DEFAULT_REVISION. Using `.get` copies that update to
        # `rebased_revision` too.
        + api.tree_status.get(
            state="OPEN",
            tree_name="fuchsia",
            prefix="1.cq.3965",
        )
        + api.gerrit_auto_submit.changes_query_test_data(iteration=1)
        + api.gerrit_auto_submit.changes_submitted_together_test_data(iteration=1)
        + api.gerrit_auto_submit.cq_success(iteration=1)
        + api.post_process(
            post_process.MustRun,
            "0.cq.3965.tree closed, do not submit",
        )
        + api.post_process(post_process.MustRun, "1.cq.3965.set CQ+2")
        + api.post_process(SubmitAttemptsEquals, rebased_revision, 2)
        + api.post_process(SubmitAttemptsEquals, DEFAULT_REVISION, 2)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("unmergeable_trivial_rebase_unknown_revision")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data(mergeable=False)
        + api.gerrit_auto_submit.rebase_test_data(new_revision=None)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965.rebase",
            "rebased, new revision unknown",
        )
        + api.post_process(RevisionIdEquals, "cq.3965.set CQ+2", "current")
        + api.post_process(post_process.DropExpectation)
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
        + api.properties(InputProperties(dry_run=True))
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
        + api.gerrit_auto_submit.options(repeat_duration_seconds=40)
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
    # Pins the exact edge of api.MAX_PRESUBMIT_VERIFIED_AGE. The window is
    # inclusive, so a vote of exactly this age is still reusable and one second
    # more is not. Without both sides pinned, swapping `>` for `>=` in the
    # freshness check would go unnoticed.
    max_presubmit_verified_age = datetime.timedelta(hours=23)
    boundary_verified_date = (now - max_presubmit_verified_age).strftime(
        "%Y-%m-%d %H:%M:%S.000000000"
    )
    just_expired_verified_date = (
        now - max_presubmit_verified_age - datetime.timedelta(seconds=1)
    ).strftime("%Y-%m-%d %H:%M:%S.000000000")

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

    max_verified_tryjob_age = datetime.timedelta(hours=23)
    pending_full_run = run_pb.Run(status=run_pb.Run.PENDING, mode="FULL_RUN")

    def verified_tryjob_data(
        status: run_pb.Run.Status = run_pb.Run.PENDING,
        mega_cq: bool = False,
        reuse_exempt_builders: Sequence[str] = (),
        **cv_kwargs: Any,
    ) -> recipe_test_api.TestData:
        # `time.step(0)` freezes the clock so tryjob ages are exact.
        return (
            api.time.step(0)
            + api.gerrit_auto_submit.options(
                reuse_exempt_builders=reuse_exempt_builders,
            )
            + api.gerrit_auto_submit.changes_query_test_data(
                user_cq=True,
                mega_cq=mega_cq,
                presubmit_verified=True,
                presubmit_verified_date=recent_verified_date,
            )
            + api.gerrit_auto_submit.changes_submitted_together_test_data()
            + api.gerrit_auto_submit.mergeable_test_data()
            + api.gerrit_auto_submit.cv_search_runs_test_data(
                status=status, **cv_kwargs
            )
        )

    # A dry run 20h after the first one reuses its tryjobs and re-stamps
    # Presubmit-Verified, so the vote is recent but the results behind it are
    # 30h old. CV would rerun them, so the bot must not pay for that.
    yield (
        test("presubmit_verified_reused_stale_tryjobs")
        + verified_tryjob_data(tryjob_create_time=now - datetime.timedelta(hours=30))
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "Presubmit-Verified tryjobs too old to reuse, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("presubmit_verified_tryjob_never_reused")
        + verified_tryjob_data(tryjob_disable_reuse=True)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "passing CV run has tryjobs CV never reuses, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("verified_tryjob_age_exactly_at_limit")
        + verified_tryjob_data(tryjob_create_time=now - max_verified_tryjob_age)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    yield (
        test("verified_tryjob_age_just_past_limit")
        + verified_tryjob_data(
            tryjob_create_time=now
            - max_verified_tryjob_age
            - datetime.timedelta(seconds=1),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "Presubmit-Verified tryjobs too old to reuse, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("verified_tryjob_no_succeeded_run")
        + verified_tryjob_data(verified_run=False)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not date Presubmit-Verified tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    non_critical_run = run_pb.Run(
        status=run_pb.Run.SUCCEEDED,
        tryjob_invocations=[
            api.gerrit_auto_submit.tryjob_invocation(critical=False),
        ],
    )
    non_critical_run.create_time.FromDatetime(now - datetime.timedelta(hours=2))
    yield (
        test("verified_tryjob_no_critical_tryjobs")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                non_critical_run,
            ],
            builds=(),
        )
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("verified_tryjob_undated_build")
        + verified_tryjob_data(tryjob_create_time=None)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not date Presubmit-Verified tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        test("verified_tryjob_lookup_failure")
        + verified_tryjob_data(tryjob_lookup_error=True)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not look up Presubmit-Verified tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # Attack: multiple critical tryjobs where one is fresh (5h) and one is stale (25h).
    # Ensures the function selects the oldest tryjob (25h) rather than the newest (5h).
    yield (
        test("verified_tryjob_multiple_critical_one_stale")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000001, critical=True
                        ),
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000002, critical=True
                        ),
                    ],
                ),
            ],
            builds=[
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000001,
                    create_time=now - datetime.timedelta(hours=5),
                ),
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000002,
                    create_time=now - datetime.timedelta(hours=25),
                ),
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "Presubmit-Verified tryjobs too old to reuse, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # Multiple critical tryjobs where all are within the limit (10h and 19h).
    # Ensures all critical tryjobs pass and takeover succeeds.
    yield (
        test("verified_tryjob_multiple_critical_all_fresh")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000001, critical=True
                        ),
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000002, critical=True
                        ),
                    ],
                ),
            ],
            builds=[
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000001,
                    create_time=now - datetime.timedelta(hours=10),
                ),
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000002,
                    create_time=now - datetime.timedelta(hours=19),
                ),
            ],
        )
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    # Attack: a non-critical tryjob is ancient (50h), but the only critical
    # tryjob is fresh (2h). The non-critical tryjob must be ignored.
    yield (
        test("verified_tryjob_stale_non_critical_ignored")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000001, critical=False
                        ),
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000002, critical=True
                        ),
                    ],
                ),
            ],
            builds=[
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000002,
                    create_time=now - datetime.timedelta(hours=2),
                ),
            ],
        )
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    # Attack: multiple critical tryjobs where one is fresh (2h) but the other
    # is undated (no create_time). An undated critical build must prevent takeover.
    yield (
        test("verified_tryjob_multiple_critical_one_undated")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000001, critical=True
                        ),
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000002, critical=True
                        ),
                    ],
                ),
            ],
            builds=[
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000001,
                    create_time=now - datetime.timedelta(hours=2),
                ),
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000002,
                    create_time=None,
                ),
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not date Presubmit-Verified tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # Attack: Buildbucket response omits one of the critical builds entirely
    # (builds.get(build_id) is None). Must safely handle None and skip takeover.
    yield (
        test("verified_tryjob_multiple_critical_one_missing_from_buildbucket")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000001, critical=True
                        ),
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000002, critical=True
                        ),
                    ],
                ),
            ],
            builds=[
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000001,
                    create_time=now - datetime.timedelta(hours=2),
                ),
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not date Presubmit-Verified tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # Attack: critical tryjob with multiple attempts where attempt[0] is reused
    # from a stale build (30h) while attempt[1] is fresh (1h).
    # Ensures attempt[0] is checked since attempt[0] decided the run.
    yield (
        test("verified_tryjob_multiple_attempts_reused_stale_first_attempt")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            critical=True,
                            attempts=[
                                api.gerrit_auto_submit.tryjob_attempt(
                                    build_id=8900000000000000001, reuse=True
                                ),
                                api.gerrit_auto_submit.tryjob_attempt(
                                    build_id=8900000000000000002, reuse=False
                                ),
                            ],
                        ),
                    ],
                ),
            ],
            builds=[
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000001,
                    create_time=now - datetime.timedelta(hours=30),
                ),
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "Presubmit-Verified tryjobs too old to reuse, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # Critical tryjob with multiple attempts where attempt[0] is a fresh retry (2h)
    # and attempt[1] is an older run (30h). Takeover succeeds.
    yield (
        test("verified_tryjob_multiple_attempts_latest_retry_fresh_first_attempt")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            critical=True,
                            attempts=[
                                api.gerrit_auto_submit.tryjob_attempt(
                                    build_id=8900000000000000001, reuse=False
                                ),
                                api.gerrit_auto_submit.tryjob_attempt(
                                    build_id=8900000000000000002, reuse=False
                                ),
                            ],
                        ),
                    ],
                ),
            ],
            builds=[
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000001,
                    create_time=now - datetime.timedelta(hours=2),
                ),
            ],
        )
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    # Attack: critical tryjob invocation has attempts=[] (empty list).
    # Tests that inv.attempts guard prevents IndexError and returns None.
    yield (
        test("verified_tryjob_critical_invocation_empty_attempts")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            critical=True,
                            attempts=[],
                        ),
                    ],
                ),
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not date Presubmit-Verified tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # SUCCEEDED run has tryjob_invocations=[] (e.g. a No-Try: true revert).
    # With no critical tryjobs to expire, takeover proceeds.
    empty_invocations_run = run_pb.Run(
        status=run_pb.Run.SUCCEEDED,
        tryjob_invocations=[],
    )
    empty_invocations_run.create_time.FromDatetime(now - datetime.timedelta(hours=2))
    yield (
        test("verified_tryjob_succeeded_run_empty_invocations")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                empty_invocations_run,
            ],
            builds=(),
        )
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Without create_time, even a 0-critical-tryjob run fails closed.
    yield (
        test("verified_tryjob_empty_invocations_undated")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(status=run_pb.Run.SUCCEEDED, tryjob_invocations=[]),
            ],
            builds=(),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not date Presubmit-Verified tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Even with no critical tryjobs, a >23h old passing run still expires.
    old_run = run_pb.Run(status=run_pb.Run.SUCCEEDED, tryjob_invocations=[])
    old_run.create_time.FromDatetime(now - datetime.timedelta(hours=30))
    yield (
        test("verified_tryjob_empty_invocations_too_old")
        + verified_tryjob_data(
            runs=[pending_full_run, old_run],
            builds=(),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "Presubmit-Verified tryjobs too old to reuse, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Attack: CV returns runs interleaved with FAILED and CANCELLED runs before
    # the latest SUCCEEDED run, followed by an older SUCCEEDED run.
    # Verifies next() finds the latest SUCCEEDED run (3h) and ignores the older (25h).
    yield (
        test("verified_tryjob_multiple_cv_runs_interleaved_picks_latest_succeeded")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(status=run_pb.Run.FAILED),
                run_pb.Run(status=run_pb.Run.CANCELLED),
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000001, critical=True
                        ),
                    ],
                ),
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000002, critical=True
                        ),
                    ],
                ),
            ],
            builds=[
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000001,
                    create_time=now - datetime.timedelta(hours=3),
                ),
            ],
        )
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    # Attack: latest SUCCEEDED run has stale tryjobs (25h), but an older SUCCEEDED
    # run has fresh tryjobs (5h). Must NOT fall back to older SUCCEEDED run.
    yield (
        test("verified_tryjob_multiple_cv_runs_latest_succeeded_stale_older_fresh")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000001, critical=True
                        ),
                    ],
                ),
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000002, critical=True
                        ),
                    ],
                ),
            ],
            builds=[
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000001,
                    create_time=now - datetime.timedelta(hours=25),
                ),
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "Presubmit-Verified tryjobs too old to reuse, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # Attack: search returns multiple runs, but none of them are SUCCEEDED.
    yield (
        test("verified_tryjob_multiple_cv_runs_none_succeeded")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(status=run_pb.Run.FAILED),
                run_pb.Run(status=run_pb.Run.CANCELLED),
                run_pb.Run(status=run_pb.Run.FAILED),
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not date Presubmit-Verified tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # On-upload runs only cover a subset of builders, so a succeeded one
    # doesn't count as the run that verified the change.
    yield (
        test("verified_tryjob_ignores_new_patchset_run")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                run_pb.Run(status=run_pb.Run.SUCCEEDED, mode="NEW_PATCHSET_RUN"),
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not date Presubmit-Verified tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # Attack: SUCCEEDED run is at the exact boundary of the 10-run search limit
    # (index 9, after 1 PENDING run and 8 FAILED runs).
    yield (
        test("verified_tryjob_cv_run_search_limit_tenth_run_is_succeeded")
        + verified_tryjob_data(
            runs=[
                pending_full_run,
                *[run_pb.Run(status=run_pb.Run.FAILED) for _ in range(8)],
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        api.gerrit_auto_submit.tryjob_invocation(
                            build_id=8900000000000000001, critical=True
                        ),
                    ],
                ),
            ],
            builds=[
                api.gerrit_auto_submit.buildbucket_build(
                    build_id=8900000000000000001,
                    create_time=now - datetime.timedelta(hours=4),
                ),
            ],
        )
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    # Attack: clock skew causes tryjob create_time to be in the future (negative age).
    # Verified tryjob age is negative, which is <= 23h, so takeover succeeds cleanly.
    yield (
        test("verified_tryjob_future_create_time_clock_skew")
        + verified_tryjob_data(tryjob_create_time=now + datetime.timedelta(minutes=10))
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    # Attack: CV run is RUNNING (not PENDING).
    # Even if Presubmit-Verified is valid, tryjob lookup must not occur because
    # the change is not waiting on quota.
    yield (
        test("verified_tryjob_not_called_when_cv_run_is_running")
        + verified_tryjob_data(status=run_pb.Run.RUNNING)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but not waiting on quota, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # A vote of exactly MAX_PRESUBMIT_VERIFIED_AGE is still inside the window.
    # `time.step(0)` freezes the simulated clock, which otherwise advances on
    # every read and would push the vote past the limit, quietly turning this
    # into a duplicate of the expiry test.
    yield (
        test("presubmit_verified_age_exactly_at_limit")
        + api.time.step(0)
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=boundary_verified_date,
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

    # One second older than the window, i.e. the smallest expiry the clock can
    # express. `presubmit_verified_expired` only covers a vote long past it.
    yield (
        test("presubmit_verified_age_just_past_limit")
        + api.time.step(0)
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=just_expired_verified_date,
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

    # A date that cannot be parsed leaves the vote's age unknown, so the vote
    # is not reusable.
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

    # The message recording the vote carries no `date` at all. An undated vote
    # must never be treated as fresh, since its age cannot be established.
    yield (
        test("presubmit_verified_undated_message")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            undated_presubmit_verified_message=True,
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

    # Real changes carry votes the recipe must ignore (Gerrit lists non-voters
    # in `all` with a value of 0) and messages that have nothing to do with the
    # label. Neither may prevent the vote's own message from being found.
    yield (
        test("presubmit_verified_ignores_zero_vote_and_unrelated_message")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            presubmit_verified_zero_vote=True,
            extra_messages=[
                {
                    "id": "msg_unrelated",
                    "author": {"_account_id": 63704, "name": "User"},
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Looks good to me",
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

    # When a new patchset invalidates a vote, Gerrit posts an "Outdated Votes"
    # notice that contains "Presubmit-Verified+1" but means the vote was
    # discarded. It also reports the new patchset, so a bare substring match
    # would read it as a fresh vote on the current patchset and bypass quota
    # on code presubmit never verified. The notice here is authored by the
    # voter, so the author check cannot reject it and only the anchored match
    # stands between this change and an unverified submit.
    yield (
        test("presubmit_verified_outdated_votes_notice_ignored")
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
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
                "rev2": {
                    "_number": 2,
                    "kind": "REWORK",
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
            },
            messages=[
                {
                    "id": "msg_vote",
                    "author": {"_account_id": 999999},
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                },
                {
                    "id": "msg_outdated",
                    "author": {"_account_id": 999999},
                    "date": recent_verified_date,
                    "message": (
                        "Uploaded patch set 2.\n\nOutdated Votes:\n"
                        "* Presubmit-Verified+1 (copy condition: is:MIN)\n"
                    ),
                    "_revision_number": 2,
                },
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

    # The counterpart notice, and the one that actually shows up in production:
    # when a new patchset satisfies the label's copy condition Gerrit carries
    # the vote forward and posts "Copied Votes". Unlike the "Outdated Votes"
    # notice, its first line really does start with "Patch Set N:", so only
    # confining the match to that first line rejects it. Matching it would date
    # the vote to the new patchset and swap this recipe's reuse rules for
    # Gerrit's copy condition, skipping the disable_reuse_footers check.
    yield (
        test("presubmit_verified_copied_votes_notice_ignored")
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
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
                "rev2": {
                    "_number": 2,
                    "kind": "REWORK",
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
            },
            messages=[
                {
                    "id": "msg_vote",
                    "author": {"_account_id": 999999},
                    "date": expired_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                },
                {
                    "id": "msg_copied",
                    "author": {"_account_id": 999999},
                    "date": recent_verified_date,
                    "message": (
                        "Patch Set 2: Commit message was updated.\n\n"
                        "Copied Votes:\n"
                        "* Presubmit-Verified+1 (copy condition: "
                        '"changekind:NO_CHANGE")\n'
                    ),
                    "_revision_number": 2,
                },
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

    # Gerrit lists every label voted in one message, so the label being looked
    # for is usually not the only one on the line.
    yield (
        test("presubmit_verified_vote_message_with_other_labels")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            messages=[
                {
                    "id": "msg_vote",
                    "author": {"_account_id": 999999},
                    "date": recent_verified_date,
                    "message": (
                        "Patch Set 1: Code-Review+2 Presubmit-Verified+1 "
                        "Commit-Queue+2\n\n(1 comment)"
                    ),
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

    # Replying to a vote quotes it into the body of the reply, prefixed with
    # "> ". The quote names the patchset the original vote applied to, so a
    # match inside the body would resurrect a vote that a later patchset may
    # have invalidated, and would date it to the reply.
    yield (
        test("presubmit_verified_quoted_vote_ignored")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            messages=[
                {
                    "id": "msg_reply",
                    "author": {"_account_id": 999999},
                    "date": recent_verified_date,
                    "message": (
                        "Patch Set 1:\n\n"
                        "> Patch Set 1: Presubmit-Verified+1\n"
                        "> presubmit passed\n"
                    ),
                    "_revision_number": 1,
                },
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

    # Several accounts can hold the label. An expired vote from one of them
    # must not end the search before a valid vote from another is considered.
    yield (
        test("presubmit_verified_expired_vote_then_valid_vote")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            extra_presubmit_verified_voters=[
                {"_account_id": 888888, "email": "second-presubmit-bot@example.com"}
            ],
            messages=[
                {
                    "id": "msg_stale_vote",
                    "author": {"_account_id": 999999},
                    "date": expired_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                },
                {
                    "id": "msg_fresh_vote",
                    "author": {"_account_id": 888888},
                    "date": recent_verified_date,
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

    # The label is configurable, and a host can carry another label that ends
    # with the configured one, e.g. "Verified" alongside "Presubmit-Verified".
    # A vote notification for the longer label says nothing about the shorter
    # one, but contains its name followed by "+1". Here the same bot holds
    # both labels, so the author check cannot reject the wrong message: the
    # stale "Verified+1" vote from patch set 1 would otherwise be read as
    # freshly applied to patch set 2 and bypass quota on a REWORK that was
    # never verified.
    yield (
        test("presubmit_verified_longer_label_vote_ignored")
        + api.gerrit_auto_submit.options(
            api.gerrit_auto_submit.host_config(
                presubmit_verified_label="Verified",
            )
        )
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev2",
            presubmit_verified=True,
            presubmit_verified_label="Verified",
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
                "rev2": {
                    "_number": 2,
                    "kind": "REWORK",
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
            },
            messages=[
                {
                    "id": "msg_verified_vote",
                    "author": {"_account_id": 999999},
                    "date": expired_verified_date,
                    "message": "Patch Set 1: Verified+1",
                    "_revision_number": 1,
                },
                {
                    "id": "msg_presubmit_verified_vote",
                    "author": {"_account_id": 999999},
                    "date": recent_verified_date,
                    "message": "Patch Set 2: Presubmit-Verified+1",
                    "_revision_number": 2,
                },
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

    # `presubmit_verified_trivial_patchset_reused` only walks a TRIVIAL_REBASE.
    # Reuse has to survive a chain of every kind in api.TRIVIAL_CHANGE_KINDS,
    # otherwise dropping one from the set would go unnoticed.
    yield (
        test("presubmit_verified_all_trivial_patchset_kinds_reused")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            revision="rev5",
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            revisions={
                "rev1": {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
                "rev2": {
                    "_number": 2,
                    "kind": "TRIVIAL_REBASE",
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
                "rev3": {
                    "_number": 3,
                    "kind": "TRIVIAL_REBASE_WITH_MESSAGE_UPDATE",
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
                "rev4": {
                    "_number": 4,
                    "kind": "NO_CODE_CHANGE",
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
                "rev5": {
                    "_number": 5,
                    "kind": "NO_CHANGE",
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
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

    # `presubmit_verified_applied_patchset_from_regex` reaches the fallback but
    # would pass for any patchset it returned, because every candidate is
    # reusable there. Here only the right answer works: the vote applies to
    # patch set 1, patch set 2 is a REWORK, so reuse must be refused. Reading
    # the patchset as 2 would wrongly bypass quota on unverified code.
    yield (
        test("presubmit_verified_patchset_from_message_text_respected")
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
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
                "rev2": {
                    "_number": 2,
                    "kind": "REWORK",
                    "commit": {"message": "Title\n\nChange-Id: I123\n"},
                },
            },
            messages=[
                {
                    # No `_revision_number`, so the patchset can only come from
                    # the message text.
                    "id": "msg1",
                    "author": {"_account_id": 999999},
                    "date": recent_verified_date,
                    "message": "Patch Set 1: Presubmit-Verified+1",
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

    def timestamp(dt: datetime.datetime) -> timestamp_pb2.Timestamp:
        # `Timestamp.FromDatetime` mutates in place and returns None, so it
        # cannot be used directly as a field value.
        ts = timestamp_pb2.Timestamp()
        ts.FromDatetime(dt)
        return ts

    def state_at(
        age: datetime.timedelta,
        revision: str = DEFAULT_REVISION,
        **change_state_kwargs: Any,
    ) -> state_pb.BuilderState:
        """State for `revision`, one attempt made `age` ago."""
        when = now - age
        return state_pb.BuilderState(
            host_states={
                "fuchsia-review.googlesource.com": state_pb.HostState(
                    change_states={
                        revision: state_pb.ChangeState(
                            submit_attempts=1,
                            last_action_time=timestamp(when),
                            last_seen_time=timestamp(when),
                            **change_state_kwargs,
                        ),
                    },
                )
            }
        )

    def backoff_state(**kwargs: Any) -> state_pb.BuilderState:
        """One minute into the 1h backoff, so retries are still blocked."""
        return state_at(datetime.timedelta(minutes=1), **kwargs)

    def expired_backoff_state(**kwargs: Any) -> state_pb.BuilderState:
        """Past the 1h backoff, so retries are allowed again."""
        return state_at(datetime.timedelta(hours=1, minutes=1), **kwargs)

    # Auto-submit's own on-behalf-of vote already consumed attempt #1, so a
    # change that only later turns out to be queued on the triggering user's
    # quota would otherwise sit through a full hour of backoff before the bot
    # could re-vote under its own quota pool -- most of the delay the takeover
    # exists to avoid.
    yield (
        test("quota_bypass_ignores_backoff")
        + api.gerrit_auto_submit.options()
        + builder_state(backoff_state())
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
            post_process.MustRun,
            "cq.3965.waiting on quota, ignoring retry backoff",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(OnBehalfOfEquals, "cq.3965.set CQ+2", None)
        + api.post_process(QuotaBypassAttempted, DEFAULT_REVISION, True)
    )

    # The exemption is specific to the quota takeover. A change auto-submit is
    # driving through its own label has no quota to escape, so it stays on the
    # ordinary retry schedule. Being backed off, it is dropped before any
    # network call, so it never checks mergeability or consults CV.
    yield (
        test("backoff_still_applies_without_quota_takeover")
        + api.gerrit_auto_submit.options()
        + builder_state(backoff_state())
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.post_process(
            post_process.DoesNotRun,
            "cq.3965.waiting on quota, ignoring retry backoff",
        )
        + api.post_process(
            post_process.StepTextEquals, "cq.3965", "waiting for next retry"
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.match-config")
        + api.post_process(post_process.DoesNotRun, "cq.3965.get mergeable")
        + api.post_process(post_process.DoesNotRun, "cq.3965.check CV run for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # CV's answer, not a guess, is what waives the backoff. A change that is
    # merely eligible for the takeover but is not actually queued on quota is
    # dropped before the backoff is ever consulted, so it cannot loop.
    yield (
        test("quota_bypass_skipped_when_cv_says_not_waiting")
        + api.gerrit_auto_submit.options()
        + builder_state(backoff_state())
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
        + api.post_process(
            post_process.DoesNotRun,
            "cq.3965.waiting on quota, ignoring retry backoff",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(QuotaBypassAttempted, DEFAULT_REVISION, False)
    )

    # Non-FULL_RUN modes (such as CQ_MODE_MEGA_FULL_RUN) are not rescued by
    # alternative CQ+2 voters in CV, so do not cast a no-op bot CQ+2 on them.
    yield (
        test("quota_bypass_skipped_for_non_full_run")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(
            runs=[
                run_pb.Run(
                    status=run_pb.Run.PENDING,
                    mode="CQ_MODE_MEGA_FULL_RUN",
                )
            ]
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but not waiting on quota, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # The exemption waives the backoff only. A closed tree still blocks the
    # takeover, so quota pressure cannot push CQ runs into a tree that is
    # deliberately holding them back -- and the blocked attempt must not spend
    # the one exemption this revision gets.
    yield (
        test("quota_bypass_respects_tree_closed")
        + api.gerrit_auto_submit.options()
        + builder_state(backoff_state())
        + mock_cq_cfg()
        + api.tree_status.get(
            state="CLOSED",
            tree_name="fuchsia",
            prefix="cq.3965",
        )
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.post_process(post_process.MustRun, "cq.3965.tree closed, do not submit")
        + api.post_process(
            post_process.DoesNotRun,
            "cq.3965.waiting on quota, ignoring retry backoff",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(QuotaBypassAttempted, DEFAULT_REVISION, False)
    )

    # First-time quota takeovers (submit_attempts == 0) already have passing
    # tryjobs, so unlike new auto-submit changes they must still respect a
    # closed tree instead of pinning bot quota slots in WAITING_FOR_SUBMISSION.
    yield (
        test("quota_bypass_respects_tree_closed_on_first_attempt")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.tree_status.get(
            state="CLOSED",
            tree_name="fuchsia",
            prefix="cq.3965",
        )
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.post_process(post_process.MustRun, "cq.3965.tree closed, do not submit")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(QuotaBypassAttempted, DEFAULT_REVISION, False)
        + api.post_process(post_process.DropExpectation)
    )

    # Unlike quota takeovers, an ordinary new auto-submit change has no
    # tryjob results yet, so it still gets its initial CQ+2 even when the
    # tree is closed.
    yield (
        test("new_change_votes_when_tree_closed")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.tree_status.get(
            state="CLOSED",
            tree_name="fuchsia",
            prefix="cq.3965",
        )
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(post_process.MustRun, "cq.3965.new change, can submit")
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Once the takeover vote has been attempted the backoff comes back. Without
    # this a vote that keeps failing would be retried on every iteration, i.e.
    # every 30 seconds for the rest of the build. The spent exemption also
    # makes the change an ordinary backed-off change, so it is dropped before
    # any network call.
    yield (
        test("quota_bypass_only_once_per_revision")
        + api.gerrit_auto_submit.options()
        + builder_state(backoff_state(quota_bypass_attempted=True))
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.post_process(
            post_process.DoesNotRun,
            "cq.3965.waiting on quota, ignoring retry backoff",
        )
        + api.post_process(
            post_process.StepTextEquals, "cq.3965", "waiting for next retry"
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.match-config")
        + api.post_process(post_process.DoesNotRun, "cq.3965.get mergeable")
        + api.post_process(post_process.DoesNotRun, "cq.3965.check CV run for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # The one-shot guard is scoped to the backoff exemption, not to the
    # takeover itself: once the backoff has expired the bot may vote again,
    # otherwise a single transient Gerrit failure would strand the change.
    yield (
        test("quota_bypass_retries_after_backoff_expires")
        + api.gerrit_auto_submit.options()
        + builder_state(
            expired_backoff_state(quota_bypass_attempted=True),
        )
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
            post_process.MustRun,
            "cq.3965.not too recent, not too many attempts, can submit",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(OnBehalfOfEquals, "cq.3965.set CQ+2", None)
    )

    # Without this the failed vote leaves submit_attempts at 0, _in_backoff
    # returns False, and the next iteration 30 seconds later retries the vote.
    yield (
        test("quota_takeover_failure_counts_as_an_attempt")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_failure()
        + api.post_process(SubmitAttemptsEquals, DEFAULT_REVISION, 1)
        + api.post_process(QuotaBypassAttempted, DEFAULT_REVISION, True)
    )

    def second_change(
        change_num: int, cq: bool = False, auto_submit: bool = False
    ) -> dict[str, Any]:
        """A raw change dict for the eligibility query, besides change 3965."""
        labels = {}
        messages = []
        if cq:
            labels["Commit-Queue"] = {
                "approved": {"_account_id": 63704, "email": "user@google.com"},
                "all": [{"_account_id": 63704, "email": "user@google.com", "value": 2}],
            }
            labels["Presubmit-Verified"] = {
                "approved": {"_account_id": 999999},
                "all": [
                    {
                        "_account_id": 999999,
                        "email": "presubmit-bot@example.com",
                        "value": 1,
                    }
                ],
            }
            messages.append(
                {
                    "id": "msg_presubmit_verified",
                    "author": {"_account_id": 999999},
                    "message": "Patch Set 1: Presubmit-Verified+1",
                    "_revision_number": 1,
                    "date": recent_verified_date,
                }
            )
        if auto_submit:
            labels["Fuchsia-Auto-Submit"] = {
                "approved": {"_account_id": 125215, "email": "labeler@google.com"}
            }
        revision = f"{change_num:040d}"
        return {
            "id": f"myProject~main~I{change_num:040d}",
            "project": "myProject",
            "branch": "main",
            "_number": change_num,
            "current_revision": revision,
            "labels": labels,
            "messages": messages,
            "revisions": {revision: {"_number": 1, "kind": "REWORK"}},
        }

    def StepsInOrder(
        check: Callable[..., bool], steps: post_process.StepODict, *names: str
    ) -> None:
        """Checks that `names` ran in the given order."""
        order = list(steps)
        check(
            all(order.index(a) < order.index(b) for a, b in itertools.pairwise(names))
        )

    # Once the iteration's takeover budget is spent, further CQ+2 changes are
    # skipped before the expensive config lookup, and wait for the next
    # iteration.
    yield (
        test("takeover_limit_per_iteration")
        + api.time.step(0)
        + api.gerrit_auto_submit.options(max_takeovers_per_iteration=1)
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            extra_changes=[second_change(3966, cq=True)],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data(change_num=3966)
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3966",
            "takeover limit for this iteration reached, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3966.match-config")
        + api.post_process(post_process.DoesNotRun, "cq.3966.set CQ+2")
        + api.post_process(QuotaBypassAttempted, f"{3966:040d}", False)
    )

    # Ordinary auto-submit votes are cast before any takeover, whatever order
    # Gerrit returns the changes in.
    yield (
        test("auto_submit_votes_before_takeovers")
        + api.time.step(0)
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
            extra_changes=[second_change(3966, auto_submit=True)],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data(change_num=3966)
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.mergeable_test_data(change_num=3966)
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_success()
        + api.gerrit_auto_submit.cq_success(change_num=3966)
        + api.post_process(StepsInOrder, "cq.3966.set CQ+2", "cq.3965.set CQ+2")
        + api.post_process(OnBehalfOfEquals, "cq.3966.set CQ+2", "125215")
        + api.post_process(post_process.DropExpectation)
    )

    # Once one dependency check fails, checks that haven't started yet are
    # skipped.
    yield (
        test("dependency_check_failure_stops_remaining_checks", status="INFRA_FAILURE")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            extra_changes=[second_change(3966, auto_submit=True)],
        )
        + api.step_data("get eligible.find dependent changes for 3965", retcode=1)
        + api.step_data("get eligible.find dependent changes for 3965 (2)", retcode=1)
        + api.step_data("get eligible.find dependent changes for 3965 (3)", retcode=1)
        + api.post_process(
            post_process.DoesNotRun,
            "get eligible.find dependent changes for 3966",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Changes on the same repo and branch share a single CQ config lookup, but
    # changes on other branches or repos don't.
    yield (
        test("cq_config_shared_by_branch")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            extra_changes=[
                second_change(3966, auto_submit=True),
                {**second_change(3967, auto_submit=True), "branch": "release"},
                {**second_change(3968, auto_submit=True), "project": "otherRepo"},
            ],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data(change_num=3966)
        + api.gerrit_auto_submit.changes_submitted_together_test_data(change_num=3967)
        + api.gerrit_auto_submit.changes_submitted_together_test_data(change_num=3968)
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.mergeable_test_data(change_num=3966)
        + api.gerrit_auto_submit.mergeable_test_data(change_num=3967)
        + api.gerrit_auto_submit.mergeable_test_data(change_num=3968)
        + api.gerrit_auto_submit.cq_success()
        + api.gerrit_auto_submit.cq_success(change_num=3966)
        + api.gerrit_auto_submit.cq_success(change_num=3967)
        + api.gerrit_auto_submit.cq_success(change_num=3968)
        + api.post_process(post_process.MustRun, "cq.3965.match-config")
        + api.post_process(post_process.DoesNotRun, "cq.3966.match-config")
        + api.post_process(post_process.MustRun, "cq.3967.match-config")
        + api.post_process(post_process.MustRun, "cq.3968.match-config")
        + api.post_process(post_process.MustRun, "cq.3966.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # A failed CQ config lookup for one change doesn't apply to other changes
    # on the same branch.
    yield (
        test("cq_config_failure_not_shared_by_branch")
        + api.gerrit_auto_submit.options()
        + mock_cq_cfg()
        + api.gerrit_auto_submit.changes_query_test_data(
            extra_changes=[second_change(3966, cq=True)],
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data(change_num=3966)
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.mergeable_test_data(change_num=3966)
        + api.step_data("cq.3965.match-config", retcode=1)
        + api.gerrit_auto_submit.cq_success()
        + api.gerrit_auto_submit.cv_search_runs_test_data(
            change_num=3966, status=run_pb.Run.RUNNING
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.MustRun, "cq.3966.match-config")
        + api.post_process(post_process.DropExpectation)
    )

    # A failed CQ config lookup isn't retried for the same change in later
    # iterations, to avoid repeating a slow lookup that's likely to fail again.
    yield (
        test("cq_config_failure_not_retried_for_change")
        + api.gerrit_auto_submit.options(repeat_duration_seconds=40)
        + mock_cq_cfg("0.cq.3965")
        + api.gerrit_auto_submit.changes_query_test_data(
            iteration=0, user_cq=True, auto_submit=False
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data(iteration=0)
        + api.gerrit_auto_submit.mergeable_test_data(iteration=0)
        + api.step_data("0.cq.3965.match-config", retcode=1)
        + api.gerrit_auto_submit.changes_query_test_data(
            iteration=1, user_cq=True, auto_submit=False
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data(iteration=1)
        + api.post_process(post_process.MustRun, "0.cq.3965.match-config")
        + api.post_process(post_process.MustRun, "1.cq.3965")
        + api.post_process(post_process.DoesNotRun, "1.cq.3965.match-config")
        + api.post_process(post_process.DropExpectation)
    )

    gas = api.gerrit_auto_submit
    passed_build_id = 8900000000000000011
    failed_build_id = 8900000000000000012

    def rerun_test(name, reuse_exempt_builders=(), **kwargs):
        """A change whose last full run failed, now queued on the user's quota.

        No Presubmit-Verified, but CV has posted its quota notice.
        """
        kwargs.setdefault("extra_messages", [gas.quota_notice_message()])
        return (
            test(name)
            + api.time.step(0)
            + gas.options(reuse_exempt_builders=reuse_exempt_builders)
            + gas.changes_query_test_data(user_cq=True, auto_submit=False, **kwargs)
            + gas.changes_submitted_together_test_data()
            + gas.mergeable_test_data()
        )

    def cv_runs(runs):
        return gas.cv_search_runs_test_data(runs=runs)

    def passed_tryjob(create_time=now - datetime.timedelta(hours=2)):
        """The build of the tryjob that passed in the failed run."""
        return api.buildbucket.simulated_get_multi(
            [gas.buildbucket_build(passed_build_id, create_time=create_time)],
            step_name="cq.3965.get tryjobs for 3965",
        )

    def one_failed_run(**kwargs):
        return [
            pending_full_run,
            gas.failed_run(
                [
                    gas.rerun_invocation(
                        builder="passed",
                        status=tryjob_pb.TryjobStatus.SUCCEEDED,
                        build_id=passed_build_id,
                    ),
                    gas.rerun_invocation(builder="linux", build_id=failed_build_id),
                ],
                **kwargs,
            ),
        ]

    rerun_build = gas.buildbucket_build(
        8900000000000000013, create_time=now - datetime.timedelta(hours=1)
    )

    # The failed tryjob was rerun by hand and passed. CV will reuse it and the
    # tryjob that passed the first time, so the bot can take over.
    yield (
        rerun_test("rerun_passed_takes_over")
        + cv_runs(one_failed_run())
        + passed_tryjob()
        + gas.rerun_search(builds=[rerun_build])
        + gas.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with failed tryjobs rerun and passed, taking over as bot",
        )
        + api.post_process(OnBehalfOfEquals, "cq.3965.set CQ+2", None)
        + api.post_process(QuotaBypassAttempted, DEFAULT_REVISION, True)
    )

    yield (
        rerun_test("rerun_not_passed")
        + cv_runs(one_failed_run())
        + gas.rerun_search(builds=[])
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "linux has not passed since the failed run, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
    )

    yield (
        rerun_test("rerun_search_failure")
        + builder_state(backoff_state())
        + cv_runs(one_failed_run())
        + gas.rerun_search(error=True)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not look up rerun tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(QuotaBypassAttempted, DEFAULT_REVISION, False)
    )

    # CV only reuses tryjobs created less than 24h ago, including the ones
    # that passed in the failed run.
    yield (
        rerun_test("rerun_passed_tryjob_too_old")
        + cv_runs(one_failed_run())
        + passed_tryjob(now - datetime.timedelta(hours=30))
        + gas.rerun_search(builds=[rerun_build])
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "passing tryjobs too old to reuse, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    yield (
        rerun_test("rerun_passed_tryjob_undated")
        + cv_runs(one_failed_run())
        + gas.rerun_search(builds=[rerun_build])
        + api.buildbucket.simulated_get_multi(
            [gas.buildbucket_build(passed_build_id, create_time=None)],
            step_name="cq.3965.get tryjobs for 3965",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not date passing tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # A newer run passed, so if there's no Presubmit-Verified it has expired
    # and there's nothing for reruns to recover. Also verifies that a
    # backed-off change spends quota_bypass_attempted so it doesn't re-query CV
    # on every 30s iteration.
    yield (
        rerun_test("rerun_latest_run_succeeded")
        + builder_state(backoff_state())
        + cv_runs(
            [
                pending_full_run,
                run_pb.Run(status=run_pb.Run.CANCELLED, mode="FULL_RUN"),
                gas.failed_run([], status=run_pb.Run.SUCCEEDED),
                gas.failed_run([gas.rerun_invocation()]),
            ]
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "no failed CV run to recover, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(QuotaBypassAttempted, DEFAULT_REVISION, True)
    )

    # A run can fail after every tryjob passed, e.g. at submission. A rerun
    # can't have fixed that.
    yield (
        rerun_test("rerun_no_failed_tryjobs")
        + cv_runs(
            [
                pending_full_run,
                gas.failed_run(
                    [gas.rerun_invocation(status=tryjob_pb.TryjobStatus.SUCCEEDED)]
                ),
            ]
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "failed CV run has no failed tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    rework_revisions = {
        "27cc4558b5a3d3387dd11ee2df7a117e7e581821": {
            "_number": 1,
            "kind": "REWORK",
            "commit": {"message": "Old\n"},
        },
        DEFAULT_REVISION: {
            "_number": 2,
            "kind": "REWORK",
            "commit": {"message": "New\n"},
        },
    }

    # The tryjobs that failed were for code that has since changed.
    yield (
        rerun_test(
            "rerun_failed_run_outdated_patchset",
            revisions=rework_revisions,
            extra_messages=[gas.quota_notice_message(patchset=2)],
        )
        + cv_runs(one_failed_run(patchset=1))
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "failed CV run is not for the current patchset, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # A trivial rebase since the failed run doesn't invalidate reruns on
    # either patchset; CV treats them as equivalent.
    yield (
        rerun_test(
            "rerun_on_trivially_rebased_patchset",
            revisions={
                **rework_revisions,
                DEFAULT_REVISION: {
                    "_number": 2,
                    "kind": "TRIVIAL_REBASE",
                    "commit": {"message": "Old\n"},
                },
            },
            extra_messages=[gas.quota_notice_message(patchset=2)],
        )
        + cv_runs(one_failed_run(patchset=1))
        + passed_tryjob()
        + gas.rerun_search(patchset=2, builds=[])
        + gas.rerun_search(patchset=1, builds=[rerun_build])
        + gas.cq_success()
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    # A quota notice from an older patchset says nothing about the current run.
    yield (
        rerun_test(
            "rerun_quota_notice_outdated_patchset",
            revisions=rework_revisions,
            extra_messages=[gas.quota_notice_message(patchset=1)],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but Presubmit-Verified missing/expired, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.check CV run for 3965")
        + api.post_process(post_process.DropExpectation)
    )

    # A tryjob CV never managed to trigger has no build, so its builder comes
    # from the config instead.
    yield (
        rerun_test("rerun_untriggered_tryjob")
        + cv_runs(
            [
                pending_full_run,
                gas.failed_run(
                    [
                        gas.rerun_invocation(
                            status=tryjob_pb.TryjobStatus.UNTRIGGERED,
                            triggered=False,
                        )
                    ]
                ),
            ]
        )
        + gas.rerun_search(builds=[rerun_build])
        + gas.cq_success()
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
    )

    unknown_builder = gas.rerun_invocation(
        status=tryjob_pb.TryjobStatus.UNTRIGGERED, triggered=False
    )
    unknown_builder.builder_config.name = "linux"
    yield (
        rerun_test("rerun_unknown_builder")
        + cv_runs(
            [
                pending_full_run,
                gas.failed_run([unknown_builder]),
            ]
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not identify failed tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # The notice alone isn't trusted: CV must still say the run is pending.
    yield (
        rerun_test("rerun_not_waiting_on_quota")
        + cv_runs([run_pb.Run(status=run_pb.Run.RUNNING)])
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "CQ+2 set by user but not waiting on quota, skipping",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Like a Presubmit-Verified takeover, this may skip the retry backoff once.
    yield (
        rerun_test("rerun_ignores_backoff")
        + cv_runs(one_failed_run())
        + passed_tryjob()
        + builder_state(previous_state_retryable)
        + gas.rerun_search(builds=[rerun_build])
        + gas.cq_success()
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    no_reuse = gas.rerun_invocation(
        builder="passed", status=tryjob_pb.TryjobStatus.SUCCEEDED
    )
    no_reuse.builder_config.disable_reuse = True
    yield (
        rerun_test("rerun_tryjob_never_reused")
        + cv_runs(
            [
                pending_full_run,
                gas.failed_run([no_reuse, gas.rerun_invocation()]),
            ]
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "failed CV run has tryjobs CV never reuses, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    # A repeat dry run on the same patchset doesn't emit a new
    # Presubmit-Verified+1 message because the voter already holds +1. With a
    # quota notice on the current patchset, CV's tryjob ages decide freshness.
    yield (
        test("presubmit_verified_stale_rerun_passed_takes_over")
        + api.time.step(0)
        + gas.options()
        + gas.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=expired_verified_date,
            extra_messages=[gas.quota_notice_message()],
        )
        + gas.changes_submitted_together_test_data()
        + gas.mergeable_test_data()
        + gas.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + gas.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(OnBehalfOfEquals, "cq.3965.set CQ+2", None)
        + api.post_process(QuotaBypassAttempted, DEFAULT_REVISION, True)
    )

    # Stale Presubmit-Verified message and tryjobs are genuinely > 23h old.
    # Also verifies that a backed-off change marks quota_bypass_attempted so it
    # doesn't re-query CV and Buildbucket on every 30s iteration.
    yield (
        test("presubmit_verified_stale_tryjobs_old")
        + api.time.step(0)
        + gas.options()
        + builder_state(backoff_state())
        + gas.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=expired_verified_date,
            extra_messages=[gas.quota_notice_message()],
        )
        + gas.changes_submitted_together_test_data()
        + gas.mergeable_test_data()
        + gas.cv_search_runs_test_data(
            status=run_pb.Run.PENDING,
            tryjob_create_time=now - datetime.timedelta(hours=30),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "Presubmit-Verified tryjobs too old to reuse, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(QuotaBypassAttempted, DEFAULT_REVISION, True)
    )

    # Stale Presubmit-Verified message, but a later full CV run on the same
    # patchset failed and the failed tryjob was manually rerun and passed.
    # Must dispatch to rerun_tryjobs_reason rather than unusable_tryjobs_reason.
    yield (
        rerun_test(
            "presubmit_verified_stale_latest_run_failed_rerun_passed",
            presubmit_verified=True,
            presubmit_verified_date=expired_verified_date,
        )
        + gas.cv_search_runs_test_data(
            runs=[
                *one_failed_run(),
                gas.failed_run(
                    [
                        gas.rerun_invocation(
                            builder="passed",
                            status=tryjob_pb.TryjobStatus.SUCCEEDED,
                            build_id=8900000000000000099,
                        )
                    ],
                    status=run_pb.Run.SUCCEEDED,
                ),
            ],
            builds=(),
        )
        + passed_tryjob()
        + gas.rerun_search(builds=[rerun_build])
        + gas.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with failed tryjobs rerun and passed, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
    )

    # Latest SUCCEEDED CV run is on an outdated (REWORK) patchset.
    yield (
        test("verified_run_on_outdated_patchset")
        + api.time.step(0)
        + gas.options()
        + gas.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            presubmit_verified=True,
            presubmit_verified_date=expired_verified_date,
            revisions=rework_revisions,
            messages=[
                {
                    "id": "msg_pv",
                    "author": {"_account_id": 999999},
                    "date": expired_verified_date,
                    "message": "Patch Set 2: Presubmit-Verified+1",
                    "_revision_number": 2,
                },
                gas.quota_notice_message(patchset=2),
            ],
        )
        + gas.changes_submitted_together_test_data()
        + gas.mergeable_test_data()
        + gas.cv_search_runs_test_data(
            runs=[
                pending_full_run,
                gas.failed_run(
                    [
                        gas.rerun_invocation(
                            status=tryjob_pb.TryjobStatus.SUCCEEDED,
                            build_id=passed_build_id,
                        )
                    ],
                    patchset=1,
                    status=run_pb.Run.SUCCEEDED,
                ),
            ],
            builds=(),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "could not date Presubmit-Verified tryjobs, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
    )

    trivial_rebase_revisions = {
        **rework_revisions,
        DEFAULT_REVISION: {
            "_number": 2,
            "kind": "TRIVIAL_REBASE",
            "commit": {"message": "Old\n"},
        },
    }
    fresh_build_id = 8900000000000000021

    def stale_copied_vote_test(
        name: str, run_patchset: int
    ) -> recipe_test_api.TestData:
        """Presubmit-Verified was cast on PS1 and copied to trivially rebased PS2."""
        return (
            test(name)
            + api.time.step(0)
            + gas.options()
            + gas.changes_query_test_data(
                user_cq=True,
                auto_submit=False,
                presubmit_verified=True,
                presubmit_verified_date=expired_verified_date,
                revisions=trivial_rebase_revisions,
                messages=[
                    {
                        "id": "msg_pv",
                        "author": {"_account_id": 999999},
                        "date": expired_verified_date,
                        "message": "Patch Set 1: Presubmit-Verified+1",
                        "_revision_number": 1,
                    },
                    gas.quota_notice_message(patchset=2),
                ],
            )
            + gas.changes_submitted_together_test_data()
            + gas.mergeable_test_data()
            + gas.cv_search_runs_test_data(
                runs=[
                    pending_full_run,
                    gas.failed_run(
                        [
                            gas.rerun_invocation(
                                status=tryjob_pb.TryjobStatus.SUCCEEDED,
                                build_id=fresh_build_id,
                            )
                        ],
                        patchset=run_patchset,
                        status=run_pb.Run.SUCCEEDED,
                    ),
                ],
                builds=[
                    gas.buildbucket_build(
                        fresh_build_id, create_time=now - datetime.timedelta(hours=1)
                    )
                ],
            )
            + gas.cq_success()
            + api.post_process(
                post_process.StepTextEquals,
                "cq.3965",
                "waiting on quota with Presubmit-Verified, taking over as bot",
            )
            + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
            + api.post_process(post_process.DropExpectation)
        )

    # The re-run passed on PS2, where the vote was only copied, so Gerrit
    # posts no new vote message on either patchset.
    yield stale_copied_vote_test(
        "presubmit_verified_stale_copied_vote_rerun_passed", run_patchset=2
    )

    # A passing run on PS1 still counts after a trivial rebase to PS2.
    yield stale_copied_vote_test(
        "verified_run_on_trivially_rebased_patchset", run_patchset=1
    )

    # A failure to fetch commit-queue.cfg while looking up a change's CQ
    # config must not abort the iteration.
    yield (
        test("config_fetch_failure_does_not_abort_iteration")
        + gas.options()
        + api.step_data(
            "cq.3965.fetch project commit-queue.cfg.get",
            retcode=1,
        )
        + gas.changes_query_test_data()
        + gas.changes_submitted_together_test_data()
        + gas.mergeable_test_data()
        + gas.cq_success()
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Verify `cq_config_for_change` matches a non-first ConfigGroup by name
    # (rather than relying on the test-only `chromium-src` -> `config_groups[0]`
    # fallback) so its `tree_status` applies.
    yield (
        test("cq_config_matches_named_group")
        + gas.options()
        + api.luci_config.mock_config(
            project="project",
            config_name="commit-queue.cfg",
            data=(
                'config_groups {\n  name: "group_a"\n}\n'
                'config_groups {\n  name: "group_b"\n'
                '  verifiers { tree_status { tree_name: "tree" } }\n}\n'
            ),
            nesting="cq.3965",
        )
        + api.step_data(
            "cq.3965.match-config",
            api.raw_io.stream_output_text("  Matched: group_b\n"),
        )
        + api.tree_status.get(
            state="OPEN",
            tree_name="tree",
            prefix="cq.3965",
        )
        + gas.changes_query_test_data()
        + gas.changes_submitted_together_test_data()
        + gas.mergeable_test_data()
        + gas.cq_success()
        + api.post_process(post_process.MustRun, "cq.3965.get current tree status")
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # A tryjob whose CV output `modeAllowlist` excludes FULL_RUN (for example
    # because active exoneration restricted reuse to dry runs) will not be
    # reused when taking over a FULL_RUN, so the bot must not vote CQ+2.
    yield (
        test("presubmit_verified_tryjob_mode_allowlist_blocks_takeover")
        + verified_tryjob_data(
            builds=[
                gas.buildbucket_build(
                    gas.TRYJOB_BUILD_ID,
                    create_time=now - datetime.timedelta(hours=1),
                    allowed_reuse_modes=["DRY_RUN", "NEW_PATCHSET_RUN"],
                )
            ]
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "passing CV run has tryjobs CV will not reuse in FULL_RUN, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # When `modeAllowlist` includes FULL_RUN, CV will reuse the tryjob and the
    # bot can take over.
    yield (
        test("presubmit_verified_tryjob_mode_allowlist_allows_full_run")
        + verified_tryjob_data(
            builds=[
                gas.buildbucket_build(
                    gas.TRYJOB_BUILD_ID,
                    create_time=now - datetime.timedelta(hours=1),
                    allowed_reuse_modes=["DRY_RUN", "FULL_RUN"],
                )
            ]
        )
        + gas.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # When Mega-CQ+1 is approved, CV will submit with CQ_MODE_MEGA_FULL_RUN, so
    # tryjobs that exclude CQ_MODE_MEGA_FULL_RUN cannot be reused.
    yield (
        test("presubmit_verified_mega_cq_mode_allowlist_blocks_takeover")
        + verified_tryjob_data(
            mega_cq=True,
            builds=[
                gas.buildbucket_build(
                    gas.TRYJOB_BUILD_ID,
                    create_time=now - datetime.timedelta(hours=1),
                    allowed_reuse_modes=["DRY_RUN", "FULL_RUN"],
                )
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "passing CV run has tryjobs CV will not reuse in CQ_MODE_MEGA_FULL_RUN, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # A manual passing rerun that restricted CV reuse away from FULL_RUN will
    # not be reused on takeover.
    restricted_rerun_build = gas.buildbucket_build(
        8900000000000000014,
        create_time=now - datetime.timedelta(hours=1),
        allowed_reuse_modes=["DRY_RUN", "NEW_PATCHSET_RUN"],
    )
    yield (
        rerun_test("rerun_manual_build_mode_allowlist_blocks_takeover")
        + cv_runs(one_failed_run())
        + gas.rerun_search(builds=[restricted_rerun_build])
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "linux passing rerun will not be reused in FULL_RUN, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # A newer passing build that disallows FULL_RUN reuse must not shadow an
    # older reusable passing build on the same patchset.
    yield (
        rerun_test("rerun_skips_non_reusable_build_on_same_patchset")
        + cv_runs(one_failed_run())
        + passed_tryjob()
        + gas.rerun_search(builds=[restricted_rerun_build, rerun_build])
        + gas.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with failed tryjobs rerun and passed, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # A passing build that disallows FULL_RUN reuse on a trivially rebased
    # patchset must not shadow a reusable build on an earlier equivalent patchset.
    yield (
        rerun_test(
            "rerun_skips_non_reusable_newer_patchset_build",
            revisions={
                **rework_revisions,
                DEFAULT_REVISION: {
                    "_number": 2,
                    "kind": "TRIVIAL_REBASE",
                    "commit": {"message": "Old\n"},
                },
            },
            extra_messages=[gas.quota_notice_message(patchset=2)],
        )
        + cv_runs(one_failed_run(patchset=1))
        + passed_tryjob()
        + gas.rerun_search(patchset=2, builds=[restricted_rerun_build])
        + gas.rerun_search(patchset=1, builds=[rerun_build])
        + gas.cq_success()
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # A tryjob that passed in the failed run must also allow FULL_RUN reuse.
    restricted_passed_build = gas.buildbucket_build(
        passed_build_id,
        create_time=now - datetime.timedelta(hours=2),
        allowed_reuse_modes=["DRY_RUN", "NEW_PATCHSET_RUN"],
    )
    yield (
        rerun_test("rerun_passed_tryjob_mode_allowlist_blocks_takeover")
        + cv_runs(one_failed_run())
        + api.buildbucket.simulated_get_multi(
            [restricted_passed_build],
            step_name="cq.3965.get tryjobs for 3965",
        )
        + gas.rerun_search(builds=[rerun_build])
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "passing tryjobs will not be reused in FULL_RUN, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Repeated polling iterations for the same change must reuse the cached
    # tryjob build (including its output.properties) instead of calling
    # buildbucket.get_multi again.
    restricted_verified_build = gas.buildbucket_build(
        gas.TRYJOB_BUILD_ID,
        create_time=now - datetime.timedelta(hours=1),
        allowed_reuse_modes=["DRY_RUN", "NEW_PATCHSET_RUN"],
    )
    yield (
        test("presubmit_verified_tryjob_cache_reused_across_iterations")
        + gas.options(repeat_duration_seconds=40)
        + gas.changes_query_test_data(
            iteration=0,
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + gas.changes_submitted_together_test_data(iteration=0)
        + gas.mergeable_test_data(iteration=0)
        + gas.cv_search_runs_test_data(iteration=0, builds=[restricted_verified_build])
        + gas.changes_query_test_data(
            iteration=1,
            user_cq=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + gas.changes_submitted_together_test_data(iteration=1)
        + gas.cv_search_runs_test_data(iteration=1, builds=())
        + api.post_process(post_process.MustRun, "0.cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.DoesNotRun, "1.cq.3965.get tryjobs for 3965")
        + api.post_process(
            post_process.StepTextEquals,
            "0.cq.3965",
            "passing CV run has tryjobs CV will not reuse in FULL_RUN, skipping",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "1.cq.3965",
            "passing CV run has tryjobs CV will not reuse in FULL_RUN, skipping",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # A patchset uploaded less than MIN_PATCHSET_AGE ago is skipped before
    # `submitted_together` so Gerrit's index has time to index newly pushed
    # parent commits, even when an earlier patchset on the same change is old.
    # A patchset uploaded earlier is still eligible even if a later message
    # (e.g. a vote) was posted within MIN_PATCHSET_AGE.
    settled_change = second_change(3966, auto_submit=True)
    settled_change["messages"] = [
        {
            "id": "msg_upload_settled",
            "_revision_number": 1,
            "date": (now - datetime.timedelta(seconds=60)).strftime(gas.FORMAT),
            "message": "Uploaded patch set 1.",
        },
        {
            "id": "msg_recent_vote",
            "_revision_number": 1,
            "date": (now - datetime.timedelta(seconds=5)).strftime(gas.FORMAT),
            "message": "Patch Set 1: Code-Review+2",
        },
    ]
    yield (
        test("recently_uploaded_patchset_skipped")
        + gas.options()
        + gas.changes_query_test_data(
            revisions={DEFAULT_REVISION: {"_number": 2, "kind": "REWORK"}},
            messages=[
                {
                    "id": "msg_upload_old_ps1",
                    "_revision_number": 1,
                    "date": (now - datetime.timedelta(hours=1)).strftime(gas.FORMAT),
                    "message": "Uploaded patch set 1.",
                },
                {
                    "id": "msg_upload_recent_ps2",
                    "_revision_number": 2,
                    "date": (now - datetime.timedelta(seconds=10)).strftime(gas.FORMAT),
                    "message": "Uploaded patch set 2.",
                },
            ],
            extra_changes=[settled_change],
        )
        + gas.changes_submitted_together_test_data(change_num=3966)
        + gas.mergeable_test_data(change_num=3966)
        + gas.cq_success(change_num=3966)
        + api.post_process(
            post_process.StepTextEquals,
            "get eligible.get changes",
            "skipped 1 recently uploaded change",
        )
        + api.post_process(
            post_process.LogEquals,
            "get eligible.get changes",
            "skipped_recent",
            "https://fuchsia-review.googlesource.com/c/myProject/+/3965",
        )
        + api.post_process(
            post_process.DoesNotRun, "get eligible.find dependent changes for 3965"
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(
            post_process.MustRun, "get eligible.find dependent changes for 3966"
        )
        + api.post_process(
            RevisionIdEquals,
            "cq.3966.get mergeable",
            settled_change["current_revision"],
        )
        + api.post_process(post_process.MustRun, "cq.3966.set CQ+2")
        + api.post_process(
            RevisionIdEquals,
            "cq.3966.set CQ+2",
            settled_change["current_revision"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # `gerrit rebase` always targets the current patchset; if a newer patchset
    # was uploaded mid-iteration, the rebased patchset number jumps by more than
    # 1, so skip voting until the new patchset is evaluated on the next pass.
    yield (
        test("unmergeable_rebase_skips_unexpected_patchset")
        + gas.options()
        + gas.changes_query_test_data()
        + gas.changes_submitted_together_test_data()
        + gas.mergeable_test_data(mergeable=False)
        + gas.rebase_test_data(new_patchset=3)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965.rebase",
            "rebased unexpected patchset (got 3, expected 2), skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    cq_perm_denied_output = {
        "message": (
            'failed to post to "https://fuchsia-review.googlesource.com/a/changes/3965/revisions/current/review", '
            'status code 403: Applying label "Commit-Queue": 2 is restricted'
        ),
        "transient": False,
    }

    # When the Fuchsia-Auto-Submit+1 voter lacks Commit-Queue+2 permission,
    # Gerrit returns a 403 restricting Commit-Queue: 2. Auto-submit should
    # immediately remove Fuchsia-Auto-Submit+1 with a clear message and drop
    # persisted state rather than retrying for hours.
    yield (
        test("cq_permission_denied_unsets_auto_submit")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cq_failure(output=cq_perm_denied_output)
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "auto-submit voter lacks Commit-Queue+2 permission",
        )
        + api.post_process(post_process.MustRun, "cq.3965.unset Fuchsia-Auto-Submit+1")
        + api.post_process(
            OnBehalfOfEquals, "cq.3965.unset Fuchsia-Auto-Submit+1", "125215"
        )
        + api.post_process(
            ReviewMessageContains,
            "cq.3965.unset Fuchsia-Auto-Submit+1",
            "does not have Commit-Queue+2 permission",
        )
        + api.post_process(RevisionAbsentFromState, DEFAULT_REVISION)
        + api.post_process(post_process.DropExpectation)
    )

    # If `set CQ+2` fails without producing JSON output (e.g. a timeout), treat
    # it as an ordinary failure rather than crashing or unsetting auto-submit.
    yield (
        test("cq_failure_without_json_output_records_attempt")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.step_data("cq.3965.set CQ+2", retcode=1)
        + api.post_process(
            post_process.DoesNotRun, "cq.3965.unset Fuchsia-Auto-Submit+1"
        )
        + api.post_process(SubmitAttemptsEquals, DEFAULT_REVISION, 1)
        + api.post_process(post_process.DropExpectation)
    )

    # If unsetting Fuchsia-Auto-Submit+1 fails after a CQ+2 permission error,
    # retain state and record the attempt so backoff prevents hammering Gerrit.
    yield (
        test("cq_permission_denied_unset_failure_records_attempt")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cq_failure(output=cq_perm_denied_output)
        + api.step_data("cq.3965.unset Fuchsia-Auto-Submit+1", retcode=1)
        + api.post_process(SubmitAttemptsEquals, DEFAULT_REVISION, 1)
        + api.post_process(post_process.DropExpectation)
    )

    # A 403 for another reason (e.g. bot missing labelAs-Commit-Queue) must not
    # unset the user's Fuchsia-Auto-Submit+1 vote.
    yield (
        test("cq_other_403_does_not_unset_auto_submit")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cq_failure(
            output={
                "message": (
                    'failed to post to "https://fuchsia-review.googlesource.com/a/changes/3965/revisions/current/review", '
                    'status code 403: not permitted to modify label "Commit-Queue" on behalf of "125215"'
                ),
                "transient": False,
            }
        )
        + api.post_process(
            post_process.DoesNotRun, "cq.3965.unset Fuchsia-Auto-Submit+1"
        )
        + api.post_process(SubmitAttemptsEquals, DEFAULT_REVISION, 1)
        + api.post_process(post_process.DropExpectation)
    )

    # A 403 during a bot quota takeover (bypass_quota=True, on_behalf_of=None)
    # reflects the bot's own permissions, not the auto-submit voter's, so it must
    # not unset Fuchsia-Auto-Submit+1.
    yield (
        test("cq_permission_denied_during_quota_takeover_does_not_unset")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data(
            user_cq=True,
            auto_submit=True,
            presubmit_verified=True,
            presubmit_verified_date=recent_verified_date,
        )
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data()
        + api.gerrit_auto_submit.cv_search_runs_test_data(status=run_pb.Run.PENDING)
        + api.gerrit_auto_submit.cq_failure(output=cq_perm_denied_output)
        + api.post_process(OnBehalfOfEquals, "cq.3965.set CQ+2", None)
        + api.post_process(
            post_process.DoesNotRun, "cq.3965.unset Fuchsia-Auto-Submit+1"
        )
        + api.post_process(SubmitAttemptsEquals, DEFAULT_REVISION, 1)
        + api.post_process(post_process.DropExpectation)
    )

    # If a change is trivially rebased before hitting a CQ+2 permission error
    # and unsetting Fuchsia-Auto-Submit+1 succeeds, neither the old revision
    # nor the rebased revision should be left in persisted state.
    yield (
        test("cq_permission_denied_after_rebase_clears_state")
        + api.gerrit_auto_submit.options()
        + api.gerrit_auto_submit.changes_query_test_data()
        + api.gerrit_auto_submit.changes_submitted_together_test_data()
        + api.gerrit_auto_submit.mergeable_test_data(mergeable=False)
        + api.gerrit_auto_submit.rebase_test_data(new_revision=rebased_revision)
        + api.gerrit_auto_submit.cq_failure(output=cq_perm_denied_output)
        + api.post_process(post_process.MustRun, "cq.3965.unset Fuchsia-Auto-Submit+1")
        + api.post_process(RevisionAbsentFromState, DEFAULT_REVISION)
        + api.post_process(RevisionAbsentFromState, rebased_revision)
        + api.post_process(post_process.DropExpectation)
    )

    exempt_builder = "project/try/static-checks"
    non_exempt_builder = "project/try/core"
    second_build_id = gas.TRYJOB_BUILD_ID + 1

    # A lightweight builder listed in `reuse_exempt_builders` (e.g.
    # static-checks, which excludes FULL_RUN reuse so CV re-runs it against
    # HEAD) must not block quota takeovers.
    yield (
        test("presubmit_verified_reuse_exempt_mode_allowlist_takes_over")
        + verified_tryjob_data(
            reuse_exempt_builders=[exempt_builder],
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        gas.tryjob_invocation(
                            build_id=gas.TRYJOB_BUILD_ID,
                            builder=exempt_builder,
                        )
                    ],
                ),
            ],
            builds=[
                gas.buildbucket_build(
                    gas.TRYJOB_BUILD_ID,
                    create_time=now - datetime.timedelta(hours=1),
                    allowed_reuse_modes=["DRY_RUN", "NEW_PATCHSET_RUN"],
                )
            ],
        )
        + gas.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # An exempt builder that is older than max_age (e.g. reused from an earlier
    # NEW_PATCHSET_RUN) does not block takeover when non-exempt builders are
    # fresh, since CV will re-run the exempt builder on FULL_RUN anyway.
    yield (
        test("presubmit_verified_reuse_exempt_stale_ignored_when_non_exempt_fresh")
        + verified_tryjob_data(
            reuse_exempt_builders=[exempt_builder],
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        gas.tryjob_invocation(
                            build_id=gas.TRYJOB_BUILD_ID,
                            builder=exempt_builder,
                        ),
                        gas.tryjob_invocation(
                            build_id=second_build_id,
                            builder=non_exempt_builder,
                        ),
                    ],
                ),
            ],
            builds=[
                gas.buildbucket_build(
                    gas.TRYJOB_BUILD_ID,
                    create_time=now - datetime.timedelta(hours=30),
                    allowed_reuse_modes=["DRY_RUN", "NEW_PATCHSET_RUN"],
                ),
                gas.buildbucket_build(
                    second_build_id,
                    create_time=now - datetime.timedelta(hours=1),
                ),
            ],
        )
        + gas.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Exempting one builder must still block takeover if another non-exempt
    # tryjob disallows FULL_RUN reuse (e.g. due to exoneration).
    yield (
        test("presubmit_verified_reuse_exempt_still_blocks_non_exempt_builder")
        + verified_tryjob_data(
            reuse_exempt_builders=[exempt_builder],
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        gas.tryjob_invocation(
                            build_id=gas.TRYJOB_BUILD_ID,
                            builder=exempt_builder,
                        ),
                        gas.tryjob_invocation(
                            build_id=second_build_id,
                            builder=non_exempt_builder,
                        ),
                    ],
                ),
            ],
            builds=[
                gas.buildbucket_build(
                    gas.TRYJOB_BUILD_ID,
                    create_time=now - datetime.timedelta(hours=1),
                    allowed_reuse_modes=["DRY_RUN", "NEW_PATCHSET_RUN"],
                ),
                gas.buildbucket_build(
                    second_build_id,
                    create_time=now - datetime.timedelta(hours=1),
                    allowed_reuse_modes=["DRY_RUN", "NEW_PATCHSET_RUN"],
                ),
            ],
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "passing CV run has tryjobs CV will not reuse in FULL_RUN, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # An exempt builder with `disable_reuse` set in CQ config also does not
    # block quota takeovers.
    yield (
        test("presubmit_verified_reuse_exempt_disable_reuse_takes_over")
        + verified_tryjob_data(
            reuse_exempt_builders=[exempt_builder],
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        gas.tryjob_invocation(
                            build_id=gas.TRYJOB_BUILD_ID,
                            builder=exempt_builder,
                            disable_reuse=True,
                        )
                    ],
                ),
            ],
            builds=[
                gas.buildbucket_build(
                    gas.TRYJOB_BUILD_ID,
                    create_time=now - datetime.timedelta(hours=1),
                )
            ],
        )
        + gas.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with Presubmit-Verified, taking over as bot",
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Even with `reuse_exempt_builders` set, a non-exempt builder with
    # `disable_reuse=True` must still block takeover.
    yield (
        test("presubmit_verified_reuse_exempt_still_blocks_non_exempt_disable_reuse")
        + verified_tryjob_data(
            reuse_exempt_builders=[exempt_builder],
            runs=[
                pending_full_run,
                run_pb.Run(
                    status=run_pb.Run.SUCCEEDED,
                    tryjob_invocations=[
                        gas.tryjob_invocation(
                            build_id=gas.TRYJOB_BUILD_ID,
                            builder=exempt_builder,
                            disable_reuse=True,
                        ),
                        gas.tryjob_invocation(
                            build_id=second_build_id,
                            builder=non_exempt_builder,
                            disable_reuse=True,
                        ),
                    ],
                ),
            ],
            builds=(),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "passing CV run has tryjobs CV never reuses, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # In the failed-run rerun recovery path, exempt builders do not block
    # takeover when their passing or rerun builds exclude FULL_RUN reuse or
    # have `disable_reuse` set; exempt passed builders are also skipped when
    # fetching Buildbucket tryjob metadata.
    exempt_passed_inv = gas.rerun_invocation(
        builder="passed",
        status=tryjob_pb.TryjobStatus.SUCCEEDED,
        build_id=passed_build_id,
    )
    exempt_passed_inv.builder_config.disable_reuse = True
    yield (
        rerun_test(
            "rerun_reuse_exempt_allows_non_reusable_passed_and_rerun",
            reuse_exempt_builders=["project/try/passed", "project/try/linux"],
        )
        + cv_runs(
            [
                pending_full_run,
                gas.failed_run(
                    [
                        exempt_passed_inv,
                        gas.rerun_invocation(builder="linux", build_id=failed_build_id),
                    ]
                ),
            ]
        )
        + gas.rerun_search(builds=[restricted_rerun_build])
        + gas.cq_success()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "waiting on quota with failed tryjobs rerun and passed, taking over as bot",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get tryjobs for 3965")
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Even with `reuse_exempt_builders` set, a non-exempt builder whose rerun
    # excludes FULL_RUN reuse must still block takeover.
    yield (
        rerun_test(
            "rerun_reuse_exempt_still_blocks_non_exempt_rerun",
            reuse_exempt_builders=["project/try/passed"],
        )
        + cv_runs(one_failed_run())
        + gas.rerun_search(builds=[restricted_rerun_build])
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "linux passing rerun will not be reused in FULL_RUN, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Even with `reuse_exempt_builders` set, a non-exempt builder with
    # `disable_reuse=True` in the failed run must still block takeover.
    non_exempt_disable_reuse_inv = gas.rerun_invocation(
        builder="linux", build_id=failed_build_id
    )
    non_exempt_disable_reuse_inv.builder_config.disable_reuse = True
    yield (
        rerun_test(
            "rerun_reuse_exempt_still_blocks_non_exempt_disable_reuse",
            reuse_exempt_builders=["project/try/passed"],
        )
        + cv_runs(
            [
                pending_full_run,
                gas.failed_run([exempt_passed_inv, non_exempt_disable_reuse_inv]),
            ]
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "failed CV run has tryjobs CV never reuses, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    def QueryEquals(check, step_odict, step_name, expected_q):
        check(gerrit_input_json(step_odict, step_name)["params"]["q"] == expected_q)

    # Secondary builders (e.g. off-peak auto-submit) can disable the
    # Commit-Queue+2 quota-takeover query so they only process changes opted in
    # via `auto_submit_label`.
    yield (
        test("disable_quota_takeover_omits_takeover_query")
        + gas.options(
            gas.host_config(auto_submit_label="Off-Peak-Auto-Submit"),
            disable_quota_takeover=True,
        )
        + gas.changes_query_test_data(auto_submit_label="Off-Peak-Auto-Submit")
        + gas.changes_submitted_together_test_data()
        + gas.mergeable_test_data()
        + gas.cq_success()
        + api.post_process(
            QueryEquals,
            "get eligible.get changes",
            (
                "is:submittable is:open -is:wip "
                "-(label:Commit-Queue+1 OR label:Commit-Queue+2) "
                "(label:Off-Peak-Auto-Submit+1 OR "
                "label:Off-Peak-Auto-Submit=ok) "
                "-age:10d -has:unresolved"
            ),
        )
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Even if a stale Gerrit index returns a Commit-Queue+2 change with a
    # quota-exhausted notice while `disable_quota_takeover=True`, the builder
    # must skip it immediately without querying CV or taking over.
    yield (
        test("disable_quota_takeover_skips_stale_cq_change")
        + gas.options(disable_quota_takeover=True)
        + gas.changes_query_test_data(
            user_cq=True,
            auto_submit=False,
            extra_messages=[gas.quota_notice_message()],
        )
        + gas.changes_submitted_together_test_data()
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3965",
            "takeover limit for this iteration reached, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.get mergeable")
        + api.post_process(post_process.DoesNotRun, "cq.3965.check CV run for 3965")
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # `max_submits_per_iteration` caps ordinary auto-submit votes per iteration
    # before making per-change RPCs for remaining changes.
    yield (
        test("max_submits_per_iteration_caps_ordinary_submits")
        + gas.options(max_submits_per_iteration=2)
        + gas.changes_query_test_data(
            extra_changes=[
                second_change(3966, auto_submit=True),
                second_change(3967, auto_submit=True),
            ]
        )
        + gas.changes_submitted_together_test_data(change_num=3965)
        + gas.changes_submitted_together_test_data(change_num=3966)
        + gas.changes_submitted_together_test_data(change_num=3967)
        + gas.mergeable_test_data(change_num=3965)
        + gas.mergeable_test_data(change_num=3966)
        + gas.cq_success(change_num=3965)
        + gas.cq_success(change_num=3966)
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.MustRun, "cq.3966.set CQ+2")
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3967",
            "submit limit for this iteration reached, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3967.get mergeable")
        + api.post_process(post_process.DoesNotRun, "cq.3967.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    def make_author_change(
        change_num: int,
        account_id: int,
        cr_date: str | None,
        as_date: str | None,
        updated: str,
    ) -> dict[str, Any]:
        c = second_change(change_num, auto_submit=True)
        c["owner"] = {"_account_id": account_id}
        c["updated"] = updated
        c["labels"]["Fuchsia-Auto-Submit"]["approved"]["_account_id"] = account_id
        msgs = []
        if as_date is not None:
            msgs.append(
                {
                    "id": f"msg_as_{change_num}",
                    "author": {"_account_id": account_id},
                    "date": as_date,
                    "message": "Patch Set 1: Fuchsia-Auto-Submit+1",
                    "_revision_number": 1,
                }
            )
        if cr_date is not None:
            c["labels"]["Code-Review"] = {"approved": {"_account_id": 999}}
            msgs.append(
                {
                    "id": f"msg_cr_{change_num}",
                    "author": {"_account_id": 999},
                    "date": cr_date,
                    "message": "Patch Set 1: Code-Review+2",
                    "_revision_number": 1,
                }
            )
        c["messages"] = msgs
        return c

    # With `max_submits_per_author_per_round=2`, eligible changes are sorted
    # oldest-ready-first (max of Code-Review+2 and auto-submit vote message
    # timestamps, falling back to `updated`) and interleaved 2 per author per
    # round.
    # Input is newest-first: [3968 (Bob 10:15), 3967 (Alice 10:10),
    # 3966 (Alice 10:05), 3965 (Alice 10:00)].
    # Round-robin order: [3965, 3966, 3968, 3967]. With cap=3, 3967 waits.
    alice_1 = make_author_change(
        3965,
        100,
        cr_date="2025-01-01 10:00:00.000000000",
        as_date="2025-01-01 09:00:00.000000000",
        updated="2025-01-01 12:00:00.000000000",
    )
    alice_2 = make_author_change(
        3966,
        100,
        cr_date="2025-01-01 09:30:00.000000000",
        as_date="2025-01-01 10:05:00.000000000",
        updated="2025-01-01 11:00:00.000000000",
    )
    alice_3 = make_author_change(
        3967,
        100,
        cr_date="2025-01-01 10:10:00.000000000",
        as_date="2025-01-01 10:10:00.000000000",
        updated="2025-01-01 10:10:00.000000000",
    )
    bob_1 = make_author_change(
        3968,
        200,
        cr_date=None,
        as_date=None,
        updated="2025-01-01 10:15:00.000000000",
    )

    yield (
        test("round_robin_two_per_author_oldest_ready_first")
        + gas.options(
            max_submits_per_iteration=3,
            max_submits_per_author_per_round=2,
        )
        + api.step_data(
            "get eligible.get changes",
            api.json.output([bob_1, alice_3, alice_2, alice_1]),
        )
        + gas.changes_submitted_together_test_data(change_num=3965)
        + gas.changes_submitted_together_test_data(change_num=3966)
        + gas.changes_submitted_together_test_data(change_num=3967)
        + gas.changes_submitted_together_test_data(change_num=3968)
        + gas.mergeable_test_data(change_num=3965)
        + gas.mergeable_test_data(change_num=3966)
        + gas.mergeable_test_data(change_num=3968)
        + gas.cq_success(change_num=3965)
        + gas.cq_success(change_num=3966)
        + gas.cq_success(change_num=3968)
        + api.post_process(
            StepsInOrder,
            "cq.3965.set CQ+2",
            "cq.3966.set CQ+2",
            "cq.3968.set CQ+2",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3967",
            "submit limit for this iteration reached, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3967.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # `poll_interval_seconds` overrides the default 30s sleep between polling
    # iterations; sleeps > 60s emit an explicit `sleep <secs>` step.
    yield (
        test("poll_interval_seconds_custom_sleep")
        + gas.options(repeat_duration_seconds=310, poll_interval_seconds=300)
        + gas.changes_query_test_data(iteration=0)
        + gas.changes_submitted_together_test_data(iteration=0)
        + gas.mergeable_test_data(iteration=0)
        + gas.cq_success(iteration=0)
        + api.step_data("1.get eligible.get changes", api.json.output([]))
        + api.post_process(post_process.MustRun, "0.cq.3965.set CQ+2")
        + api.post_process(post_process.MustRun, "sleep 300")
        + api.post_process(post_process.MustRun, "1.get eligible.get changes")
        + api.post_process(post_process.DropExpectation)
    )

    # If sleeping `poll_interval_seconds` would run past
    # `repeat_duration_seconds`, stop immediately instead of sleeping past the
    # deadline and voting in an extra iteration.
    yield (
        test("poll_interval_seconds_does_not_overrun_repeat_duration")
        + gas.options(repeat_duration_seconds=100, poll_interval_seconds=300)
        + gas.changes_query_test_data(iteration=0)
        + gas.changes_submitted_together_test_data(iteration=0)
        + gas.mergeable_test_data(iteration=0)
        + gas.cq_success(iteration=0)
        + api.post_process(post_process.MustRun, "0.cq.3965.set CQ+2")
        + api.post_process(post_process.DoesNotRun, "sleep 300")
        + api.post_process(post_process.DoesNotRun, "1.get eligible.get changes")
        + api.post_process(post_process.DropExpectation)
    )

    # Round-robin rotation carries across polling iterations and the per-
    # iteration submit cap resets on each iteration. With cap=2 and N=2:
    # - Iteration 0 serves Alice's two oldest CLs (3965, 3966) and hits cap.
    # - Iteration 1 resumes after Alice, so Bob (3968) goes before Alice's
    #   remaining CL (3967).
    yield (
        test("round_robin_resumes_across_iterations")
        + gas.options(
            repeat_duration_seconds=40,
            max_submits_per_iteration=2,
            max_submits_per_author_per_round=2,
        )
        + api.step_data(
            "0.get eligible.get changes",
            api.json.output([bob_1, alice_3, alice_2, alice_1]),
        )
        + gas.changes_submitted_together_test_data(iteration=0, change_num=3965)
        + gas.changes_submitted_together_test_data(iteration=0, change_num=3966)
        + gas.changes_submitted_together_test_data(iteration=0, change_num=3967)
        + gas.changes_submitted_together_test_data(iteration=0, change_num=3968)
        + gas.mergeable_test_data(iteration=0, change_num=3965)
        + gas.mergeable_test_data(iteration=0, change_num=3966)
        + gas.cq_success(iteration=0, change_num=3965)
        + gas.cq_success(iteration=0, change_num=3966)
        + api.step_data(
            "1.get eligible.get changes",
            api.json.output([bob_1, alice_3]),
        )
        + gas.changes_submitted_together_test_data(iteration=1, change_num=3967)
        + gas.changes_submitted_together_test_data(iteration=1, change_num=3968)
        + gas.mergeable_test_data(iteration=1, change_num=3968)
        + gas.mergeable_test_data(iteration=1, change_num=3967)
        + gas.cq_success(iteration=1, change_num=3968)
        + gas.cq_success(iteration=1, change_num=3967)
        + api.post_process(
            StepsInOrder,
            "0.cq.3965.set CQ+2",
            "0.cq.3966.set CQ+2",
            "1.cq.3968.set CQ+2",
            "1.cq.3967.set CQ+2",
        )
        + api.post_process(post_process.DoesNotRun, "0.cq.3968.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # When `max_submits_per_iteration` cuts off mid-turn (e.g. N=2, cap=1),
    # partial-turn progress carries across iterations: Alice gets 3965 in iter
    # 0 and finishes her 2-CL turn with 3966 in iter 1, then iter 2 rotates to
    # Bob (3968) ahead of Alice's 3967.
    yield (
        test("round_robin_partial_turn_resumes_across_iterations")
        + gas.options(
            repeat_duration_seconds=50,
            max_submits_per_iteration=1,
            max_submits_per_author_per_round=2,
        )
        + api.step_data(
            "0.get eligible.get changes",
            api.json.output([bob_1, alice_3, alice_2, alice_1]),
        )
        + gas.changes_submitted_together_test_data(iteration=0, change_num=3965)
        + gas.changes_submitted_together_test_data(iteration=0, change_num=3966)
        + gas.changes_submitted_together_test_data(iteration=0, change_num=3967)
        + gas.changes_submitted_together_test_data(iteration=0, change_num=3968)
        + gas.mergeable_test_data(iteration=0, change_num=3965)
        + gas.cq_success(iteration=0, change_num=3965)
        + api.step_data(
            "1.get eligible.get changes",
            api.json.output([bob_1, alice_3, alice_2]),
        )
        + gas.changes_submitted_together_test_data(iteration=1, change_num=3966)
        + gas.changes_submitted_together_test_data(iteration=1, change_num=3967)
        + gas.changes_submitted_together_test_data(iteration=1, change_num=3968)
        + gas.mergeable_test_data(iteration=1, change_num=3966)
        + gas.cq_success(iteration=1, change_num=3966)
        + api.step_data(
            "2.get eligible.get changes",
            api.json.output([bob_1, alice_3]),
        )
        + gas.changes_submitted_together_test_data(iteration=2, change_num=3967)
        + gas.changes_submitted_together_test_data(iteration=2, change_num=3968)
        + gas.mergeable_test_data(iteration=2, change_num=3968)
        + gas.cq_success(iteration=2, change_num=3968)
        + api.post_process(
            StepsInOrder,
            "0.cq.3965.set CQ+2",
            "1.cq.3966.set CQ+2",
            "2.cq.3968.set CQ+2",
        )
        + api.post_process(post_process.DoesNotRun, "2.cq.3967.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # A second round-robin round submits remaining changes when cap allows, and
    # changes currently in backoff do not consume an author's round-robin turn
    # ahead of their healthy CLs.
    # Here Alice's oldest CL (3965) is in backoff; with N=1 and cap=3, the
    # healthy order is [3966 (Alice round 1), 3968 (Bob round 1),
    # 3967 (Alice round 2)], while 3965 is deferred after ready changes.
    yield (
        test("round_robin_second_round_submits_and_skips_backoff")
        + gas.options(
            max_submits_per_iteration=3,
            max_submits_per_author_per_round=1,
        )
        + builder_state(backoff_state(revision=alice_1["current_revision"]))
        + api.step_data(
            "get eligible.get changes",
            api.json.output([bob_1, alice_3, alice_2, alice_1]),
        )
        + gas.changes_submitted_together_test_data(change_num=3965)
        + gas.changes_submitted_together_test_data(change_num=3966)
        + gas.changes_submitted_together_test_data(change_num=3967)
        + gas.changes_submitted_together_test_data(change_num=3968)
        + gas.mergeable_test_data(change_num=3966)
        + gas.mergeable_test_data(change_num=3967)
        + gas.mergeable_test_data(change_num=3968)
        + gas.cq_success(change_num=3966)
        + gas.cq_success(change_num=3967)
        + gas.cq_success(change_num=3968)
        + api.post_process(
            StepsInOrder,
            "cq.3966.set CQ+2",
            "cq.3968.set CQ+2",
            "cq.3967.set CQ+2",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # A CL cached as unmergeable in an earlier iteration is deferred behind the
    # author's healthy CLs so it cannot keep burning their round-1 turn.
    yield (
        test("round_robin_defers_cached_merge_conflict")
        + gas.options(
            repeat_duration_seconds=40,
            max_submits_per_iteration=1,
            max_submits_per_author_per_round=1,
        )
        + api.step_data(
            "0.get eligible.get changes",
            api.json.output([alice_1]),
        )
        + gas.changes_submitted_together_test_data(iteration=0, change_num=3965)
        + gas.mergeable_test_data(iteration=0, change_num=3965, mergeable=False)
        + api.step_data("0.cq.3965.rebase", retcode=1)
        + api.step_data(
            "1.get eligible.get changes",
            api.json.output([alice_2, alice_1]),
        )
        + gas.changes_submitted_together_test_data(iteration=1, change_num=3965)
        + gas.changes_submitted_together_test_data(iteration=1, change_num=3966)
        + gas.mergeable_test_data(iteration=1, change_num=3966)
        + gas.cq_success(iteration=1, change_num=3966)
        + api.post_process(post_process.MustRun, "1.cq.3966.set CQ+2")
        + api.post_process(
            post_process.StepTextEquals,
            "1.cq.3965",
            "submit limit for this iteration reached, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "1.cq.3965.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # Hitting `max_submits_per_iteration` skips remaining ordinary changes
    # while still allowing quota-takeover candidates (and takeovers do not
    # consume `_submits_remaining`).
    yield (
        test("max_submits_per_iteration_does_not_block_quota_takeovers")
        + api.time.step(0)
        + gas.options(max_submits_per_iteration=1)
        + gas.changes_query_test_data(
            extra_changes=[
                second_change(3966, auto_submit=True),
                second_change(3967, cq=True),
            ]
        )
        + gas.changes_submitted_together_test_data(change_num=3965)
        + gas.changes_submitted_together_test_data(change_num=3966)
        + gas.changes_submitted_together_test_data(change_num=3967)
        + gas.mergeable_test_data(change_num=3965)
        + gas.mergeable_test_data(change_num=3967)
        + gas.cv_search_runs_test_data(
            change_num=3967,
            status=run_pb.Run.PENDING,
        )
        + gas.cq_success(change_num=3965)
        + gas.cq_success(change_num=3967)
        + api.post_process(post_process.MustRun, "cq.3965.set CQ+2")
        + api.post_process(
            post_process.StepTextEquals,
            "cq.3966",
            "submit limit for this iteration reached, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "cq.3966.set CQ+2")
        + api.post_process(post_process.MustRun, "cq.3967.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )

    # `max_submits_per_iteration` is shared across all configured hosts.
    yield (
        test("max_submits_per_iteration_shared_across_hosts")
        + gas.options(
            gas.host_config(gerrit_host="fuchsia-review.googlesource.com"),
            gas.host_config(gerrit_host="test-review.googlesource.com"),
            max_submits_per_iteration=2,
        )
        + gas.changes_query_test_data(
            gerrit_host="fuchsia",
            change_num=3965,
            extra_changes=[second_change(3966, auto_submit=True)],
        )
        + gas.changes_submitted_together_test_data(
            gerrit_host="fuchsia", change_num=3965
        )
        + gas.changes_submitted_together_test_data(
            gerrit_host="fuchsia", change_num=3966
        )
        + gas.mergeable_test_data(gerrit_host="fuchsia", change_num=3965)
        + gas.mergeable_test_data(gerrit_host="fuchsia", change_num=3966)
        + gas.cq_success(gerrit_host="fuchsia", change_num=3965)
        + gas.cq_success(gerrit_host="fuchsia", change_num=3966)
        + gas.changes_query_test_data(
            gerrit_host="test",
            change_num=1234,
            revision="abcdef",
            extra_changes=[second_change(1235, auto_submit=True)],
        )
        + gas.changes_submitted_together_test_data(gerrit_host="test", change_num=1234)
        + gas.changes_submitted_together_test_data(gerrit_host="test", change_num=1235)
        + api.post_process(post_process.MustRun, "fuchsia.cq.3965.set CQ+2")
        + api.post_process(post_process.MustRun, "fuchsia.cq.3966.set CQ+2")
        + api.post_process(
            post_process.StepTextEquals,
            "test.cq.1234",
            "submit limit for this iteration reached, skipping",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "test.cq.1235",
            "submit limit for this iteration reached, skipping",
        )
        + api.post_process(post_process.DoesNotRun, "test.cq.1234.set CQ+2")
        + api.post_process(post_process.DoesNotRun, "test.cq.1235.set CQ+2")
        + api.post_process(post_process.DropExpectation)
    )
