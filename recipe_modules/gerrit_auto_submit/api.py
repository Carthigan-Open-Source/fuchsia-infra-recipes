# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import contextlib
import dataclasses
import datetime
import enum
import itertools
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

from google.protobuf import json_format

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builder_common as builder_common_pb2,
    builds_service as builds_service_pb2,
    common as common_pb2,
)
from PB.go.chromium.org.luci.cv.api.config.v2 import config as cq_config_pb2
from PB.go.chromium.org.luci.cv.api.v0 import run as run_pb, tryjob as tryjob_pb
from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.gerrit_auto_submit import (
    options as options_pb,
    state as state_pb,
)

from RECIPE_MODULES.fuchsia.tree_status import api as tree_status_api
from RECIPE_MODULES.fuchsia.utils import pluralize

if TYPE_CHECKING:
    from . import DEPS, TEST_API

# Timeout for Gerrit API operations.
GERRIT_TIMEOUT = datetime.timedelta(minutes=2)

# Wait briefly after a new patchset is uploaded before checking its stack via
# `submitted_together`. Gerrit's `submitted_together` reads the change's current
# patchset from NoteDb (strongly consistent) and then looks up its Git parent
# commits in the secondary change index (eventually consistent). Right after a
# stack push, the parent's new commit may not be indexed yet, causing
# `submitted_together` to return an empty list as if the change were standalone.
MIN_PATCHSET_AGE = datetime.timedelta(seconds=30)

# Maximum number of concurrent Gerrit requests when checking a batch of changes.
MAX_CONCURRENT_GERRIT_REQUESTS = 10

DEFAULT_MAX_ATTEMPTS = 4

# We check that the Presubmit-Verified+1 vote is less than 23 hours old. The
# vote is applied when the CQ run finishes, so it is never older than the
# tryjobs behind it, and those are bounded by MAX_VERIFIED_TRYJOB_AGE below.
# Matching that limit lets this cheap check filter stale changes early without
# rejecting any whose tryjobs CV would still reuse.
MAX_PRESUBMIT_VERIFIED_AGE = datetime.timedelta(hours=23)
# The vote only bounds how long ago CV concluded the CL passed. A dry run can
# reuse tryjobs instead of launching them and still re-stamp
# Presubmit-Verified, so the tryjobs themselves are bounded separately. CV
# won't reuse a tryjob created 24h or more ago. Since this checks the oldest
# tryjob directly, an hour of slack is enough.
MAX_VERIFIED_TRYJOB_AGE = datetime.timedelta(hours=23)

# How many of a change's most recent CV runs to scan for the one that stamped
# Presubmit-Verified.
CV_RUN_SEARCH_LIMIT = 10

# Defensive cap on passing rerun builds fetched per builder/patchset when
# scanning past builds that disallow reuse in the submitting CV run mode.
RERUN_SEARCH_LIMIT = 10

# Text of the message CV posts when a run is waiting on the triggering user's
# quota. Used only to narrow which changes without Presubmit-Verified are worth
# a CV lookup; CV itself is still asked whether the run is pending.
QUOTA_EXHAUSTED_NOTICE = "has exhausted their run quota"

# Error message returned by Gerrit when voting Commit-Queue+2 on behalf of a
# user who lacks Commit-Queue+2 permission. Bot-side 403s (such as missing
# `labelAs-Commit-Queue`) return a different Gerrit message, so matching this
# string alone excludes them without depending on the gerrit CLI's wrapper text.
CQ_PERMISSION_DENIED_ERROR = 'Applying label "Commit-Queue": 2 is restricted'

TRIVIAL_CHANGE_KINDS = frozenset(
    {
        "TRIVIAL_REBASE",
        "TRIVIAL_REBASE_WITH_MESSAGE_UPDATE",
        "NO_CODE_CHANGE",
        "NO_CHANGE",
    }
)


# The return type of api.gerrit.change.change_details().
Change = dict[str, Any]


TreeStatusCache = dict[str, tree_status_api.TreeStatus]


@dataclasses.dataclass(frozen=True)
class CQConfigKey:
    """Everything that determines which CQ config group a change matches."""

    gerrit_host: str
    # The change's Gerrit repo, as opposed to `project`, the LUCI project.
    repo: str
    branch: str
    project: str
    cq_config_name: str


@dataclasses.dataclass(frozen=True)
class CQConfigInfo:
    """CQ config group settings relevant to change submission."""

    tree_name: str | None
    disable_reuse_footers: frozenset[str] = frozenset()


# How many quota takeovers one iteration may make, across all hosts, unless
# overridden by `Options.max_takeovers_per_iteration`.
DEFAULT_MAX_TAKEOVERS_PER_ITERATION = 10

# Default sleep interval between polling iterations when
# `Options.repeat_duration_seconds` is set.
DEFAULT_POLL_INTERVAL_SECONDS = 30


class PresubmitVerified(enum.Enum):
    NONE = enum.auto()  # no usable vote, or it doesn't apply to the current patchset
    STALE = enum.auto()  # applies to the current patchset, but its message is > 23h old
    FRESH = enum.auto()  # applies and the message is recent


class SetCQResult(enum.Enum):
    SUCCESS = enum.auto()
    PERMISSION_DENIED = enum.auto()
    FAILED = enum.auto()


class GerritAutoSubmitApi(recipe_api.RecipeApi):
    """Implements a builder that auto-submits CLs.

    Gerrit project.config permissions required by service accounts that use this
    module's `__call__` method:
      - label-Commit-Queue
      - labelAs-Commit-Queue
      - labelAs-Fuchsia-Auto-Submit (or whatever auto-submit label you use)
      - rebase
    """

    m: DEPS
    test_api: TEST_API

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Cache mergeability results in memory instead of in builder state so
        # that trivial rebases get retried on every new auto-submit build in
        # case a previous failure was spurious, e.g. failed due to a Gerrit
        # outage or some other reason besides a merge conflict.
        self._mergeability_cache = {}
        # Maps a revision that auto-submit rebased in this build to the
        # revision of the patchset the rebase created (or None if Gerrit did
        # not report it), so that `_set_commit_queue` can target the rebased
        # revision and `submit` can copy retry state over to it.
        # (`gerrit_dependency_satisfy` also calls `attempt_conflict_resolution`,
        # so entries from those calls remain in the map unused.)
        self._rebased_revisions: dict[str, str | None] = {}
        # Quota takeovers still allowed in the current iteration (shared across
        # all hosts). Reset by `_one_iteration`.
        self._takeovers_remaining = 0
        # Ordinary auto-submit votes still allowed in the current iteration
        # (shared across all hosts), or None when unlimited. Reset by
        # `_one_iteration`.
        self._submits_remaining: int | None = None
        # Round-robin state carried across polling iterations within a build so
        # `max_submits_per_author_per_round` stays fair even when
        # `max_submits_per_iteration` is small. Keyed by `(gerrit_host, author)`
        # because Gerrit `_account_id` values are scoped per host.
        # `_author_last_served` tracks the monotonic sequence of each author's
        # most recently completed turn, and `_author_turn_submits` tracks
        # partial-turn progress.
        self._author_last_served: dict[tuple[str, int | None], int] = {}
        self._author_turn_submits: dict[tuple[str, int | None], int] = {}
        self._round_robin_seq = 0
        self._cq_config_cache: dict[CQConfigKey, CQConfigInfo] = {}
        # Changes whose CQ config lookup failed or matched no group, along with
        # their change numbers.
        self._unmatched_changes: set[tuple[CQConfigKey, int]] = set()
        # Cache finished critical tryjob builds (plus whether output.properties
        # were fetched) in memory across polling iterations so waiting CLs do
        # not re-fetch large output properties from Buildbucket on every pass.
        self._tryjob_build_cache: dict[
            tuple[str | int, int], tuple[build_pb2.Build, bool]
        ] = {}

    def _get_change_url(self, gerrit_host: str, change: Change) -> str:
        return f"https://{gerrit_host}/c/{change['project']}/+/{change['_number']}"

    def _parse_gerrit_timestamp(
        self, timestamp: str | None
    ) -> datetime.datetime | None:
        """Parses a Gerrit timestamp, returning None if absent or malformed."""
        if not timestamp:
            return None
        try:
            # Gerrit reports nanosecond precision, e.g.
            # "2025-01-01 11:30:00.000000000", which strptime cannot parse.
            return datetime.datetime.strptime(
                timestamp.split(".")[0], "%Y-%m-%d %H:%M:%S"
            )
        except (ValueError, TypeError):
            return None

    def _label_vote_message(
        self,
        change: Change,
        vote: dict,
        label: str,
        value: int = 1,
    ) -> tuple[dict, int] | None:
        """Returns the message recording `vote` on `label`, and its patchset.

        The vote object itself cannot say when the vote was cast: the
        `luci gerrit` CLI unmarshals Gerrit's response through a struct that
        models only the account fields and `value`, so `date` is dropped
        before the recipe ever sees it. Messages survive that round trip.

        The match is anchored to Gerrit's own "Patch Set N: <label>+<value>"
        vote notification, and confined to that first line. Gerrit posts two
        other kinds of notice that also contain "<label>+<value>" but are not
        votes: "Outdated Votes" when a new patchset invalidates a vote, and
        "Copied Votes" when a new patchset satisfies the label's copy
        condition. Both list the label below a blank line and report the newest
        patchset, so a bare substring search would date a vote to a patchset it
        was never cast on. Confining the match to the first line also stops text
        quoted in a reply body from counting as a vote.

        Skipping Gerrit vote-outdate or "Copied Votes" notices is safe because
        invalidated votes are dropped to 0 by Gerrit and won't match the
        eligibility query anyway. If one did arrive, skipping the notice forces
        the system to evaluate the original vote message (original patchset/date).
        This is the safe direction: the vote must still clear age and patchset
        checks, whereas matching the notice would incorrectly present a discarded
        vote as a fresh vote on the current patchset. This also allows the recipe
        to apply its own reuse rules instead of inheriting Gerrit's.

        The label name must also stand on its own: a host can define both
        "Verified" and "Presubmit-Verified", and a vote on the longer one
        says nothing about the shorter one.
        """
        vote_message = re.compile(
            rf"^Patch Set (\d+):.*(?<![-\w]){re.escape(label)}\+{value}(?!\d)"
        )
        voter_account_id = vote.get("_account_id")
        for msg in reversed(change.get("messages", [])):
            match = vote_message.search(msg.get("message", ""))
            if not match:
                continue
            msg_author_id = msg.get("author", {}).get("_account_id")
            if voter_account_id and msg_author_id and msg_author_id != voter_account_id:
                continue
            # Prefer the structured field. The anchor guarantees the message
            # text also carries the number, for the rare message without it.
            return msg, msg.get("_revision_number", int(match.group(1)))

        return None

    def _get_latest_patchset(self, change: Change) -> int:
        current_rev = change.get("current_revision")
        if current_rev and "revisions" in change:
            rev_info = change["revisions"].get(current_rev)
            if rev_info and "_number" in rev_info:
                return rev_info["_number"]
        return change.get("current_revision_number", 1)

    def _latest_patchset_upload_time(self, change: Change) -> datetime.datetime | None:
        """Returns the earliest message timestamp on the current patchset.

        `luci gerrit` drops `revisions[rev].created`, so we infer when the
        current patchset was uploaded from the earliest message recorded on it
        (Gerrit's upload notice).
        """
        latest_patchset = self._get_latest_patchset(change)
        timestamps = [
            ts
            for msg in change.get("messages", [])
            if msg.get("_revision_number") == latest_patchset
            and (ts := self._parse_gerrit_timestamp(msg.get("date"))) is not None
        ]
        return min(timestamps, default=None)

    def is_presubmit_verified_reusable(
        self,
        change: Change,
        applied_patchset: int,
        disable_reuse_footers: frozenset[str] = frozenset(),
    ) -> bool:
        """Returns whether a passing CV run on `applied_patchset` still applies.

        When `applied_patchset` is older than the latest patchset, every
        intervening patchset must be in `TRIVIAL_CHANGE_KINDS` and must
        preserve every footer in `disable_reuse_footers`. Callers checking
        reuse across patchsets must fetch `change` with `ALL_REVISIONS` and
        `ALL_COMMITS`.
        """
        latest_patchset = self._get_latest_patchset(change)

        if latest_patchset < applied_patchset:
            return False

        if latest_patchset == applied_patchset:
            return True

        revisions = change.get("revisions", {})
        revs_by_number = {r["_number"]: r for r in revisions.values() if "_number" in r}

        applied_rev = revs_by_number.get(applied_patchset)
        if not applied_rev:
            return False

        applied_commit_msg = applied_rev.get("commit", {}).get("message", "")

        for p in range(applied_patchset + 1, latest_patchset + 1):
            rev = revs_by_number.get(p)
            if not rev:
                return False

            if rev.get("kind") not in TRIVIAL_CHANGE_KINDS:
                return False

            commit_msg = rev.get("commit", {}).get("message", "")
            for footer in disable_reuse_footers:
                if self.m.git.read_commit_footer(
                    applied_commit_msg, footer
                ) != self.m.git.read_commit_footer(commit_msg, footer):
                    return False

        return True

    def _presubmit_verified_state(
        self,
        change: Change,
        now: datetime.datetime,
        presubmit_verified_label: str,
        disable_reuse_footers: frozenset[str] = frozenset(),
    ) -> PresubmitVerified:
        label_info = change.get("labels", {}).get(presubmit_verified_label, {})
        state = PresubmitVerified.NONE
        for vote in label_info.get("all", []):
            if vote.get("value") != 1:
                continue

            found = self._label_vote_message(change, vote, presubmit_verified_label)
            if found is None:
                # Without a message, neither the vote's age nor the patchset
                # it applied to can be established.
                continue
            msg, applied_patchset = found

            vote_time = self._parse_gerrit_timestamp(msg.get("date"))
            if vote_time is None:
                continue

            if not self.is_presubmit_verified_reusable(
                change,
                applied_patchset,
                disable_reuse_footers,
            ):
                continue

            if now - vote_time <= MAX_PRESUBMIT_VERIFIED_AGE:
                return PresubmitVerified.FRESH
            state = PresubmitVerified.STALE

        return state

    def get_eligible_changes(
        self,
        gerrit_host: str,
        auto_submit_label: str,
        presubmit_verified_label: str | None = None,
        now: datetime.datetime | None = None,
    ) -> list[Change]:
        # Look for submittable changes that have Auto-Submit+1 with no active CQ
        # vote (standard auto-submit)
        label_query = (
            "-(label:Commit-Queue+1 OR label:Commit-Queue+2) "
            f"(label:{auto_submit_label}+1 OR label:{auto_submit_label}=ok)"
        )
        if presubmit_verified_label:
            # Also look for submittable changes that have CQ+2 and either
            # Presubmit-Verified+1 or a run CV has reported as waiting on
            # quota (quota bypass sweeper). The latter covers failed runs whose
            # tryjobs were rerun by hand, which never get Presubmit-Verified.
            label_query = (
                "("
                "(label:Commit-Queue+2 "
                f"(label:{presubmit_verified_label}+1 "
                f'OR comment:"{QUOTA_EXHAUSTED_NOTICE}")) '
                "OR "
                f"({label_query})"
                ")"
            )
        raw_query = " ".join(
            [
                "is:submittable",
                "is:open",
                "-is:wip",
                label_query,
                # Ignore changes that haven't been updated in a while to keep
                # response sizes small. We look back at least a few days to ensure
                # that we can recover missed CLs in case the auto-submit builder
                # breaks for a while.
                "-age:10d",
                # Ignore changes with unresolved comments so that changes don't
                # get submitted until all reviewer feedback has been addressed.
                "-has:unresolved",
            ]
        )
        query_step = self.m.gerrit.change_query(
            name="get changes",
            query_string=raw_query,
            query_params=[
                "CURRENT_REVISION",
                # Include information about who set which label, so we can remove
                # the auto-submit label on behalf of the person who set it when
                # necessary.
                "LABELS",
                # Needed for `email` on label voters; with only LABELS, Gerrit
                # returns bare `_account_id` and bot detection cannot work.
                "DETAILED_ACCOUNTS",
                "MESSAGES",
                "ALL_REVISIONS",
                "ALL_COMMITS",
            ],
            host=gerrit_host,
            max_attempts=3,
            timeout=GERRIT_TIMEOUT,
            test_data=cast(recipe_test_api.RecipeTestApi, self.m.json.test_api).output(
                []
            ),
        )
        changes = query_step.json.output

        now = now or self.m.time.utcnow()
        settled_changes = []
        skipped_recent = []
        for change in changes:
            upload_time = self._latest_patchset_upload_time(change)
            if upload_time is not None and now - upload_time < MIN_PATCHSET_AGE:
                skipped_recent.append(change)
                continue
            settled_changes.append(change)
        if skipped_recent:
            query_step.presentation.step_text = (
                f"skipped {pluralize('recently uploaded change', skipped_recent)}"
            )
            query_step.presentation.logs["skipped_recent"] = "\n".join(
                self._get_change_url(gerrit_host, c) for c in skipped_recent
            )

        # The query often returns 100+ changes, most of them in stacks, and
        # checking each one's stack serially took over a minute per iteration.
        sem = self.m.futures.make_bounded_semaphore(MAX_CONCURRENT_GERRIT_REQUESTS)

        aborted = False

        def has_no_unsubmitted_dependencies(change: Change) -> bool:
            nonlocal aborted
            with sem:
                # One failure fails the whole iteration, but the enclosing step
                # still waits for every spawned future. So skip the remaining
                # checks rather than continuing to query a failing Gerrit host.
                if aborted:
                    return False
                try:
                    return self._has_no_unsubmitted_dependencies(gerrit_host, change)
                except Exception:
                    aborted = True
                    raise

        futures = [
            self.m.futures.spawn(has_no_unsubmitted_dependencies, c)
            for c in settled_changes
        ]
        return [c for c, f in zip(settled_changes, futures, strict=True) if f.result()]

    def _has_no_unsubmitted_dependencies(
        self, gerrit_host: str, change: Change
    ) -> bool:
        """Returns whether `change` has no unsubmitted parent changes."""
        # Use a single step per change, since this runs for every queried
        # change on every iteration and Buildbucket limits the total size of a
        # build's steps.
        step = self.m.gerrit.unsubmitted_changes_in_stack(
            f"find dependent changes for {change['_number']}",
            self.m.url.unquote(change["id"]),
            query_params=["NON_VISIBLE_CHANGES"],
            host=gerrit_host,
            max_attempts=3,
            timeout=GERRIT_TIMEOUT,
        )
        other_changes_info = step.json.output

        eligible = (
            len(other_changes_info["changes"]) <= 1
            and other_changes_info.get("non_visible_changes", 0) == 0
        )
        step.presentation.step_summary_text = (
            "eligible" if eligible else "found dependent changes, not submitting"
        )
        return eligible

    def _cq_plus_two_votes(self, change: Change) -> list[dict]:
        """Returns the ApprovalInfo entries holding a Commit-Queue+2 vote."""
        return [
            vote
            for vote in change.get("labels", {}).get("Commit-Queue", {}).get("all", [])
            if vote.get("value") == 2
        ]

    def _cq_votes_identifiable(self, cq_votes: Sequence[dict]) -> bool:
        """Whether Commit-Queue+2 voters can be told apart by account.

        Gerrit only returns `email` when DETAILED_ACCOUNTS is requested and the
        caller is allowed to see it. Without it `_is_cq_set_by_auto_submit`
        cannot recognize the bot's own vote and would re-take-over the same
        change on every sweep, so callers must skip instead. The query option
        is pinned by the `query_requests_detailed_accounts` test.
        """
        return all("email" in vote for vote in cq_votes)

    def _is_cq_set_by_auto_submit(self, cq_votes: Sequence[dict]) -> bool:
        """Checks whether this bot already holds a Commit-Queue+2 vote itself.

        Only meaningful when `_cq_votes_identifiable` is true.

        Votes the bot cast with `on_behalf_of` are recorded by Gerrit under the
        impersonated user, and ApprovalInfo carries no `real_account` field, so
        they are deliberately not reported here. That lets the quota bypass
        still take over a change the bot previously voted on for its owner.
        """
        bot_service_account = self.m.buildbucket.swarming_task_service_account
        if not bot_service_account:
            return False

        # `approved` names only one approver and may be the human when both the
        # user and the bot voted +2, so every +2 vote has to be checked.
        return any(vote.get("email") == bot_service_account for vote in cq_votes)

    def _search_cv_runs(
        self, project: str, gerrit_host: str, change: Change
    ) -> list[run_pb.Run]:
        """Returns the change's most recent CV runs, newest first.

        Raises StepFailure if CV cannot be reached. Callers must not treat that
        as "not waiting": doing so silently disables the takeover.
        """
        return self.m.change_verifier.search_runs(
            project=project,
            cls=(gerrit_host, change["_number"]),
            limit=CV_RUN_SEARCH_LIMIT,
            step_name=f"check CV run for {change['_number']}",
        )

    def _is_waiting_on_quota(self, runs: Sequence[run_pb.Run]) -> bool:
        """Checks if a change is currently waiting on quota in CV."""
        # A PENDING FULL_RUN is one CV has accepted but not started, i.e.
        # queued behind the triggering user's quota. Non-FULL_RUN modes (e.g.
        # CQ_MODE_MEGA_FULL_RUN) are not rescued by alternative CQ+2 voters.
        return (
            bool(runs)
            and runs[0].status == run_pb.Run.PENDING
            and runs[0].mode == self.m.cv.FULL_RUN
        )

    def is_full_cv_run(self, run: run_pb.Run, patchset: int | None = None) -> bool:
        """Whether `run` is a full CQ run, optionally against `patchset`.

        On-upload (NEW_PATCHSET_RUN) runs are excluded since they only run a
        small subset of builders.
        """
        if run.mode == self.m.cv.NEW_PATCHSET_RUN:
            return False
        return patchset is None or run.cls[0].patchset == patchset

    def _latest_completed_full_run(
        self, runs: Sequence[run_pb.Run]
    ) -> run_pb.Run | None:
        """Returns the newest full CV run that finished (SUCCEEDED or FAILED)."""
        return next(
            (
                r
                for r in runs
                if r.status in (run_pb.Run.SUCCEEDED, run_pb.Run.FAILED)
                and self.is_full_cv_run(r)
            ),
            None,
        )

    def _should_check_verified_tryjobs(
        self, pv: PresubmitVerified, runs: Sequence[run_pb.Run]
    ) -> bool:
        """Whether to verify reuse via the latest passing run vs. failed reruns."""
        if pv is PresubmitVerified.FRESH:
            return True
        if pv is PresubmitVerified.NONE:
            return False
        latest_run = self._latest_completed_full_run(runs)
        return latest_run is None or latest_run.status == run_pb.Run.SUCCEEDED

    def _latest_passing_full_run(
        self,
        change: Change,
        runs: Sequence[run_pb.Run],
        disable_reuse_footers: frozenset[str] = frozenset(),
    ) -> run_pb.Run | None:
        """Returns the newest full CV run that SUCCEEDED and is reusable on `change`."""
        run = next(
            (
                r
                for r in runs
                if r.status == run_pb.Run.SUCCEEDED and self.is_full_cv_run(r)
            ),
            None,
        )
        if (
            run
            and run.cls
            and not self.is_presubmit_verified_reusable(
                change, run.cls[0].patchset, disable_reuse_footers
            )
        ):
            return None
        return run

    def _target_submit_mode(self, change: Change) -> str:
        """Returns the CV Run mode needed to submit `change`."""
        if change.get("labels", {}).get("Mega-CQ", {}).get("approved"):
            return "CQ_MODE_MEGA_FULL_RUN"
        return self.m.cv.FULL_RUN

    def _build_allows_mode_reuse(self, build: build_pb2.Build, mode: str) -> bool:
        """Returns whether CV allows reusing `build` for a Run of `mode`."""
        raw_output = build.output.properties.fields.get("$recipe_engine/cq/output")
        if raw_output is None:
            return True
        cv_out = json_format.MessageToDict(raw_output)
        reusability = cv_out.get("reusability") if isinstance(cv_out, dict) else None
        allowlist = (
            reusability.get("modeAllowlist") or reusability.get("mode_allowlist")
            if isinstance(reusability, dict)
            else None
        )
        return not allowlist or mode in allowlist

    def _invocation_builders_by_build_id(
        self, run: run_pb.Run
    ) -> dict[int, builder_common_pb2.BuilderID]:
        return {
            inv.attempts[0].result.buildbucket.id: builder
            for inv in run.tryjob_invocations
            if inv.attempts
            and inv.attempts[0].result.buildbucket.id
            and (builder := self._invocation_builder(inv)) is not None
        }

    def _is_reuse_exempt(
        self,
        builder: builder_common_pb2.BuilderID | None,
        reuse_exempt_builders: frozenset[str],
    ) -> bool:
        if not reuse_exempt_builders or builder is None:
            return False
        return (
            f"{builder.project}/{builder.bucket}/{builder.builder}"
            in reuse_exempt_builders
        )

    def unusable_tryjobs_details(
        self,
        now: datetime.datetime,
        change: Change,
        runs: Sequence[run_pb.Run],
        disable_reuse_footers: frozenset[str] = frozenset(),
        max_age: datetime.timedelta = MAX_VERIFIED_TRYJOB_AGE,
        check_mode_allowlist: bool = False,
        require_reuse: bool = True,
        reuse_exempt_builders: frozenset[str] = frozenset(),
    ) -> tuple[str | None, datetime.timedelta | None, list[str]]:
        """Checks whether the latest passing run's tryjobs can be relied on.

        Returns `(reason, oldest_tryjob_age, blocked_build_refs)` where
        `blocked_build_refs` lists any mode-restricted tryjob builders/URLs when
        `check_mode_allowlist` rejects the passing run.

        Args:
            check_mode_allowlist: When True, fetch Buildbucket output properties
                and reject builds whose CV reusability mode allowlist excludes
                the target submitting mode.
            require_reuse: When True, reject runs that contain a critical
                builder with `disable_reuse` set in CQ config (because CV
                would trigger a fresh build on CQ+2 instead of reusing it).
                Callers that submit directly without handing off to CQ+2 can
                pass False to still enforce `max_age` without blocking on
                `disable_reuse`.
            reuse_exempt_builders: Full builder names
                (`<project>/<bucket>/<builder>`) whose non-reusable tryjobs
                (via `disable_reuse` or `modeAllowlist`) are allowed for CQ+2
                quota takeovers. Callers such as `gerrit_dependency_satisfy`
                leave this empty so atomic submission remains strict.
        """
        passing_run = self._latest_passing_full_run(change, runs, disable_reuse_footers)
        if require_reuse and passing_run is not None:
            # If any critical builder has tryjob reuse disabled in CQ config
            # (e.g. to invalidate build caches), CV will never reuse its build on
            # subsequent runs and will always trigger a fresh build.
            critical = [inv for inv in passing_run.tryjob_invocations if inv.critical]
            if any(
                inv.builder_config.disable_reuse
                and not self._is_reuse_exempt(
                    self._invocation_builder(inv), reuse_exempt_builders
                )
                for inv in critical
            ):
                return "passing CV run has tryjobs CV never reuses", None, []

        try:
            builds = self._passing_tryjob_builds(
                change,
                passing_run,
                include_output_properties=check_mode_allowlist,
            )
        except self.m.step.StepFailure:
            return "could not look up Presubmit-Verified tryjobs", None, []
        builders = (
            self._invocation_builders_by_build_id(passing_run)
            if passing_run is not None
            else {}
        )
        age_builds = (
            [
                b
                for b in builds
                if not self._is_reuse_exempt(builders.get(b.id), reuse_exempt_builders)
            ]
            if builds and reuse_exempt_builders
            else builds
        )
        tryjob_age = self._oldest_tryjob_age(now, passing_run, age_builds or builds)
        if tryjob_age is None:
            return "could not date Presubmit-Verified tryjobs", None, []
        if tryjob_age > max_age:
            return "Presubmit-Verified tryjobs too old to reuse", tryjob_age, []
        if check_mode_allowlist and builds:
            target_mode = self._target_submit_mode(change)
            blocked = [
                b
                for b in builds
                if not self._build_allows_mode_reuse(b, target_mode)
                and not self._is_reuse_exempt(builders.get(b.id), reuse_exempt_builders)
            ]
            if blocked:
                blocked_refs = [
                    (
                        f"{builders[b.id].builder} "
                        f"(https://cr-buildbucket.appspot.com/build/{b.id})"
                    )
                    if b.id in builders
                    else f"https://cr-buildbucket.appspot.com/build/{b.id}"
                    for b in blocked
                ]
                return (
                    f"passing CV run has tryjobs CV will not reuse in {target_mode}",
                    tryjob_age,
                    blocked_refs,
                )
        return None, tryjob_age, []

    def unusable_tryjobs_reason(
        self,
        now: datetime.datetime,
        change: Change,
        runs: Sequence[run_pb.Run],
        disable_reuse_footers: frozenset[str] = frozenset(),
        max_age: datetime.timedelta = MAX_VERIFIED_TRYJOB_AGE,
        check_mode_allowlist: bool = False,
        require_reuse: bool = True,
        reuse_exempt_builders: frozenset[str] = frozenset(),
    ) -> tuple[str | None, datetime.timedelta | None]:
        """Checks whether the latest passing run's tryjobs can be relied on.

        Returns why they can't, or None if they are no older than `max_age` (and
        reusable in the submitting CV run mode when `check_mode_allowlist` is
        True), along with the age of the oldest tryjob if it could be
        determined.

        Args:
            check_mode_allowlist: When True, fetch Buildbucket output properties
                and reject builds whose CV reusability mode allowlist excludes
                the target submitting mode.
            require_reuse: When True, reject runs that contain a critical
                builder with `disable_reuse` set in CQ config (because CV
                would trigger a fresh build on CQ+2 instead of reusing it).
                Callers that submit directly without handing off to CQ+2 can
                pass False to still enforce `max_age` without blocking on
                `disable_reuse`.
            reuse_exempt_builders: Full builder names
                (`<project>/<bucket>/<builder>`) whose non-reusable tryjobs
                are allowed for CQ+2 quota takeovers.
        """
        reason, tryjob_age, _ = self.unusable_tryjobs_details(
            now,
            change,
            runs,
            disable_reuse_footers=disable_reuse_footers,
            max_age=max_age,
            check_mode_allowlist=check_mode_allowlist,
            require_reuse=require_reuse,
            reuse_exempt_builders=reuse_exempt_builders,
        )
        return reason, tryjob_age

    def _passing_tryjob_builds(
        self,
        change: Change,
        passing_run: run_pb.Run | None,
        include_output_properties: bool = False,
    ) -> list[build_pb2.Build] | None:
        """Returns critical tryjob builds for `passing_run`, or None if any is missing/undated.

        Raises StepFailure if Buildbucket cannot be reached.
        """
        if passing_run is None:
            return None
        critical = [inv for inv in passing_run.tryjob_invocations if inv.critical]
        if not critical:
            return []
        # Only critical tryjobs decide whether a run passes. The first attempt
        # is the latest, and for a reused attempt it names the reused build.
        build_ids = [
            inv.attempts[0].result.buildbucket.id for inv in critical if inv.attempts
        ]
        if not build_ids:
            return None
        return self._get_tryjob_builds(
            change,
            build_ids,
            include_output_properties=include_output_properties,
        )

    def _oldest_tryjob_age(
        self,
        now: datetime.datetime,
        passing_run: run_pb.Run | None,
        builds: Sequence[build_pb2.Build] | None,
    ) -> datetime.timedelta | None:
        """Returns the age of the oldest critical tryjob in `builds`, or None."""
        if passing_run is None or builds is None:
            return None
        if not builds:
            # CV skips launching critical tryjobs on e.g. No-Try: true reverts,
            # so there are no critical builds that could expire in Buildbucket.
            if not passing_run.HasField("create_time"):
                return None
            return now - passing_run.create_time.ToDatetime()
        return now - min(b.create_time.ToDatetime() for b in builds)

    def _get_tryjob_builds(
        self,
        change: Change,
        build_ids: Sequence[int],
        include_output_properties: bool = False,
    ) -> list[build_pb2.Build] | None:
        """Returns dated Build protos for `build_ids`, or None if any is missing/undated.

        Raises StepFailure if Buildbucket cannot be reached.
        """
        if not build_ids:
            return []
        change_key = change.get("id", change["_number"])
        missing_ids = [
            build_id
            for build_id in dict.fromkeys(build_ids)
            if (change_key, build_id) not in self._tryjob_build_cache
            or (
                include_output_properties
                and not self._tryjob_build_cache[(change_key, build_id)][1]
            )
        ]
        if missing_ids:
            fields = frozenset({"id", "create_time"})
            if include_output_properties:
                fields = fields | {"output.properties"}
            # Upstream buildbucket.get_multi() is mistyped as returning a
            # (StepData, dict) tuple, but actually returns dict[int, Build].
            fetched = cast(
                dict[int, build_pb2.Build],
                self.m.buildbucket.get_multi(
                    missing_ids,
                    step_name=f"get tryjobs for {change['_number']}",
                    fields=fields,
                ),
            )
            for build_id, build in fetched.items():
                if build.HasField("create_time"):
                    self._tryjob_build_cache[(change_key, build_id)] = (
                        build,
                        include_output_properties,
                    )
        result = []
        for build_id in build_ids:
            cached = self._tryjob_build_cache.get((change_key, build_id))
            if cached is None:
                return None
            result.append(cached[0])
        return result

    def _has_quota_notice(self, change: Change) -> bool:
        """Whether CV reported a run on the current patchset waiting on quota."""
        latest_patchset = self._get_latest_patchset(change)
        return any(
            QUOTA_EXHAUSTED_NOTICE in msg.get("message", "")
            and msg.get("_revision_number") == latest_patchset
            for msg in change.get("messages", [])
        )

    def _invocation_builder(
        self, invocation: tryjob_pb.TryjobInvocation
    ) -> builder_common_pb2.BuilderID | None:
        """Returns the builder a tryjob invocation ran on, if known."""
        if invocation.attempts:
            result = invocation.attempts[0].result
            if result.HasField("buildbucket") and result.buildbucket.HasField(
                "builder"
            ):
                return result.buildbucket.builder
        # An attempt that was never triggered has no result, but the config
        # still names the builder as "<project>/<bucket>/<builder>".
        parts = invocation.builder_config.name.split("/")
        if len(parts) != 3 or not all(parts):
            return None
        return builder_common_pb2.BuilderID(
            project=parts[0], bucket=parts[1], builder=parts[2]
        )

    def _find_passing_rerun(
        self,
        gerrit_host: str,
        change: Change,
        builder: builder_common_pb2.BuilderID,
        patchsets: Sequence[int],
        since: datetime.datetime,
        target_mode: str,
        require_mode_reuse: bool = True,
    ) -> tuple[build_pb2.Build | None, bool]:
        """Returns `(reusable_build, saw_non_reusable)` for `builder` on `patchsets`.

        CV searches Buildbucket for builds of the CL it didn't launch itself,
        e.g. ones rerun from Gerrit, scanning newest-to-oldest and skipping
        builds that disallow reuse in `target_mode` (when `require_mode_reuse`
        is True). Only builds created after `since` are considered.

        Raises StepFailure if Buildbucket cannot be reached.
        """
        saw_non_reusable = False
        for patchset in reversed(patchsets):
            predicate = builds_service_pb2.BuildPredicate(
                builder=builder,
                status=common_pb2.SUCCESS,
                gerrit_changes=[
                    common_pb2.GerritChange(
                        host=gerrit_host,
                        project=change["project"],
                        change=change["_number"],
                        patchset=patchset,
                    )
                ],
            )
            predicate.create_time.start_time.FromDatetime(since)
            builds = self.m.buildbucket.search(
                predicate=predicate,
                limit=RERUN_SEARCH_LIMIT,
                step_name=f"find passing rerun of {builder.builder} on patchset {patchset}",
                fields=frozenset({"id", "create_time", "output.properties"}),
            )
            for build in builds:
                if not require_mode_reuse or self._build_allows_mode_reuse(
                    build, target_mode
                ):
                    return build, saw_non_reusable
                saw_non_reusable = True
        return None, saw_non_reusable

    def rerun_tryjobs_reason(
        self,
        now: datetime.datetime,
        gerrit_host: str,
        change: Change,
        runs: Sequence[run_pb.Run],
        disable_reuse_footers: frozenset[str] = frozenset(),
        max_age: datetime.timedelta = MAX_VERIFIED_TRYJOB_AGE,
        reuse_exempt_builders: frozenset[str] = frozenset(),
    ) -> str | None:
        """Checks whether the latest failed run's tryjobs have all since passed.

        Users often rerun just the failed tryjobs of a failed CQ run. No run
        has passed, so Presubmit-Verified is never stamped, but CV will reuse
        the passing reruns along with the tryjobs that passed the first time.
        This checks for exactly that from CV and Buildbucket directly.

        Returns why the change doesn't qualify, or None if it does.
        """
        run = self._latest_completed_full_run(runs)
        if run is None or run.status != run_pb.Run.FAILED:
            return "no failed CV run to recover"
        if len(run.cls) != 1 or not self.is_presubmit_verified_reusable(
            change, run.cls[0].patchset, disable_reuse_footers
        ):
            return "failed CV run is not for the current patchset"

        critical = [inv for inv in run.tryjob_invocations if inv.critical]
        # CV relaunches these on every run, so a passing result says nothing
        # about how the bot's run will go.
        if any(
            inv.builder_config.disable_reuse
            and not self._is_reuse_exempt(
                self._invocation_builder(inv), reuse_exempt_builders
            )
            for inv in critical
        ):
            return "failed CV run has tryjobs CV never reuses"
        passed_build_ids = [
            inv.attempts[0].result.buildbucket.id
            for inv in critical
            if inv.status == tryjob_pb.TryjobStatus.SUCCEEDED
            and inv.attempts
            and not self._is_reuse_exempt(
                self._invocation_builder(inv), reuse_exempt_builders
            )
        ]
        not_passed = [
            inv for inv in critical if inv.status != tryjob_pb.TryjobStatus.SUCCEEDED
        ]
        # A failed run with no failed critical tryjob failed for some other
        # reason, e.g. at submission, which a rerun can't have fixed.
        if not not_passed:
            return "failed CV run has no failed tryjobs"

        builders = [self._invocation_builder(inv) for inv in not_passed]
        if any(b is None for b in builders):
            return "could not identify failed tryjobs"

        target_mode = self._target_submit_mode(change)
        # Reruns must postdate the failed run, and be young enough for CV to
        # reuse; those that passed in the run are dated separately below.
        since = max(run.create_time.ToDatetime(), now - max_age)
        patchsets = range(run.cls[0].patchset, self._get_latest_patchset(change) + 1)
        try:
            for builder in builders:
                assert builder is not None
                rerun, saw_non_reusable = self._find_passing_rerun(
                    gerrit_host,
                    change,
                    builder,
                    patchsets,
                    since,
                    target_mode,
                    require_mode_reuse=not self._is_reuse_exempt(
                        builder, reuse_exempt_builders
                    ),
                )
                if not rerun:
                    if saw_non_reusable:
                        return (
                            f"{builder.builder} passing rerun will not be reused "
                            f"in {target_mode}"
                        )
                    return f"{builder.builder} has not passed since the failed run"
            passed_builds = self._get_tryjob_builds(
                change, passed_build_ids, include_output_properties=True
            )
        except self.m.step.StepFailure:
            return "could not look up rerun tryjobs"
        if passed_builds is None:
            return "could not date passing tryjobs"
        if passed_builds and (
            now - min(b.create_time.ToDatetime() for b in passed_builds) > max_age
        ):
            return "passing tryjobs too old to reuse"
        if passed_builds and any(
            not self._build_allows_mode_reuse(b, target_mode) for b in passed_builds
        ):
            return f"passing tryjobs will not be reused in {target_mode}"
        return None

    def _auto_submit_approver(
        self, change: Change, auto_submit_label: str
    ) -> int | None:
        """Returns the account ID that set the auto-submit label, if any.

        Changes picked up by the CQ+2 + Presubmit-Verified quota bypass path
        may have no auto-submit label at all, so callers must handle None.
        """
        return (
            change.get("labels", {})
            .get(auto_submit_label, {})
            .get("approved", {})
            .get("_account_id")
        )

    def _is_cq_permission_denied(self, exc: recipe_api.StepFailure) -> bool:
        """Whether a failed `set CQ+2` step failed because the voter lacks CQ+2."""
        assert exc.result is not None
        message = (exc.result.json.output or {}).get("message", "")
        return CQ_PERMISSION_DENIED_ERROR in message

    def _set_commit_queue(
        self,
        gerrit_host: str,
        change: Change,
        auto_submit_label: str,
        bypass_quota: bool = False,
    ) -> SetCQResult:
        # For ordinary auto-submit, vote on behalf of the auto-submit labeler so
        # CQ quota is billed to them. When taking over a run queued on the
        # user's quota, omit `on_behalf_of` to add the bot's own CQ+2 alongside
        # the user's; CV rescues the PENDING run by billing an eligible CQ+2
        # voter with available quota. Note that the user's CQ+2 stays, so
        # removing only their own vote won't cancel CQ (CV would re-trigger on
        # the bot's vote); to cancel, the user must vote CR-2 or leave an
        # unresolved comment.
        account_id = (
            None
            if bypass_quota
            else self._auto_submit_approver(change, auto_submit_label)
        )
        # Pin the vote to the revision we evaluated instead of "current". If a
        # newer patchset was uploaded mid-iteration (whose parent may not yet be
        # indexed for `submitted_together`, or whose labels may differ), Gerrit
        # records the vote on the outdated revision and does not copy
        # Commit-Queue forward, so CV will not trigger on the newer patchset. If
        # we just rebased the change ourselves, vote on the rebased revision.
        revision = change["current_revision"]
        if revision in self._rebased_revisions:
            revision = self._rebased_revisions[revision] or "current"
        try:
            self.m.gerrit.set_review(
                name="set CQ+2",
                change_id=self.m.url.unquote(change["id"]),
                labels={"Commit-Queue": 2},
                revision=revision,
                on_behalf_of=account_id,
                host=gerrit_host,
                notify="NONE",
                timeout=GERRIT_TIMEOUT,
            )
            return SetCQResult.SUCCESS
        except self.m.step.StepFailure as exc:
            if not bypass_quota and self._is_cq_permission_denied(exc):
                return SetCQResult.PERMISSION_DENIED
            return SetCQResult.FAILED

    def _unset_auto_submit(
        self,
        gerrit_host: str,
        change: Change,
        auto_submit_label: str,
        message: str,
    ) -> bool:
        # Callers must only reach this for changes that actually have the
        # auto-submit label set; see `_auto_submit_approver`.
        account_id = self._auto_submit_approver(change, auto_submit_label)
        step = self.m.gerrit.set_review(
            name=f"unset {auto_submit_label}+1",
            change_id=self.m.url.unquote(change["id"]),
            message=message,
            labels={auto_submit_label: 0},
            on_behalf_of=account_id,
            host=gerrit_host,
            notify="OWNER",
            ok_ret="any",
            timeout=GERRIT_TIMEOUT,
        )
        return step.retcode == 0

    def filter_state(
        self, now: datetime.datetime, host_state: state_pb.HostState
    ) -> None:
        delete = []
        for revision, change_state in host_state.change_states.items():
            age = now - change_state.last_seen_time.ToDatetime()
            # Clean up info about revisions that haven't been seen in the last
            # day, probably because they've been submitted or a newer patchset
            # has been uploaded.
            if age > datetime.timedelta(days=1):
                delete.append(revision)
        for revision in delete:
            del host_state.change_states[revision]

    def _in_backoff(
        self, now: datetime.datetime, change_state: state_pb.ChangeState
    ) -> bool:
        # Report whether the retry backoff for this change is still running.
        if change_state.submit_attempts == 0:
            return False
        # Exponential backoff: wait 1 hour before retrying after the first
        # attempt, 2 hours after the second attempt, 4 after the third, etc.
        next_action_time = change_state.last_action_time.ToDatetime() + (
            datetime.timedelta(hours=2 ** (change_state.submit_attempts - 1))
        )
        return now < next_action_time

    def can_try_submit(
        self,
        change_state: state_pb.ChangeState,
        tree_status: tree_status_api.TreeStatus | None,
        backoff_waived: bool = False,
        bypass_quota: bool = False,
    ) -> bool:
        # Haven't attempted presubmit yet on this change, do an initial attempt
        # even if the tree is closed.
        #
        # It's important to do an initial CQ attempt even when the tree is
        # closed; otherwise there would be a surge of CQ runs when the tree
        # reopens, which would risk overwhelming infrastructure resources. Doing
        # an initial attempt produces reusable results for all tryjobs that
        # succeed, so they will not need to be rerun when the tree reopens,
        # limiting the magnitude of the surge that happens when the tree
        # reopens.
        #
        # Quota takeovers already have passing tryjobs, so voting while the
        # tree is closed produces no new results and only pins bot quota slots
        # in WAITING_FOR_SUBMISSION (or queues tryjobs that may age out >24h).
        if change_state.submit_attempts == 0 and not bypass_quota:
            self.m.step.empty("new change, can submit")
            return True

        if tree_status and not tree_status.open:
            # Don't retry CQ if the tree is closed, to avoid pointlessly wasting
            # resources by repeatedly retrying broken builders.
            self.m.step.empty("tree closed, do not submit")
            return False

        if backoff_waived:
            self.m.step.empty("waiting on quota, ignoring retry backoff")
            return True

        if change_state.submit_attempts == 0:
            self.m.step.empty("new change, can submit")
            return True

        self.m.step.empty("not too recent, not too many attempts, can submit")
        return True

    def attempt_conflict_resolution(
        self,
        revision: str,
        change: Change,
        gerrit_host: str,
        dry_run: bool,
        use_cache: bool = True,
    ) -> bool:
        """Try to resolve trivial merge conflicts, if any.

        Returns True if the change was already mergeable or becomes mergeable
        after conflict resolution, false if it's not mergeable.

        Args:
            use_cache: Reuse an earlier result for the same revision from
                within this build. Another change landing on the target branch
                can change mergeability without changing the revision, so
                callers that act on the result long after it was first
                computed should disable this.
        """
        if not use_cache or revision not in self._mergeability_cache:
            self._mergeability_cache[revision] = self._attempt_conflict_resolution_impl(
                revision, change, gerrit_host, dry_run
            )
        return self._mergeability_cache[revision]

    def _attempt_conflict_resolution_impl(
        self, revision: str, change: Change, gerrit_host: str, dry_run: bool
    ) -> bool:
        change_id = self.m.url.unquote(change["id"])
        try:
            change_mergeability = self.m.gerrit.get_mergeable(
                "get mergeable",
                change_id,
                revision_id=revision,
                host=gerrit_host,
                max_attempts=3,
                timeout=GERRIT_TIMEOUT,
                test_data=cast(
                    recipe_test_api.RecipeTestApi, self.m.json.test_api
                ).output({"mergeable": True}),
            ).json.output
        except self.m.step.StepFailure:  # pragma: no cover
            # If this query fails we shouldn't fail the entire
            # auto-submit run, and instead skip this change and continue
            # trying to process other changes.
            return False

        if change_mergeability["mergeable"] or dry_run:
            return change_mergeability["mergeable"]

        # Gerrit sometimes detects false positive merge conflicts in
        # changes that are part of a stack where previous changes have
        # already been submitted. These merge conflicts can be resolved
        # trivially by doing a no-op rebase.
        rebase_step = self.m.gerrit.rebase(
            "rebase",
            change_id,
            host=gerrit_host,
            ok_ret="any",
            timeout=GERRIT_TIMEOUT,
            # Don't transfer ownership of the change to the auto-submit
            # service account, as that would remove any implicit OWNERS
            # approval from the change author.
            on_behalf_of_uploader=True,
        )
        if rebase_step.retcode != 0:
            return False
        # Gerrit responds with the rebased change, including its new current
        # revision.
        rebased_change = rebase_step.json.output or {}
        new_revision = rebased_change.get("current_revision")
        if new_revision:
            new_patchset = rebased_change.get("current_revision_number") or (
                (rebased_change.get("revisions") or {}).get(new_revision) or {}
            ).get("_number")
            expected_patchset = self._get_latest_patchset(change) + 1
            if new_patchset and new_patchset != expected_patchset:
                # `gerrit rebase` always targets the current patchset; if the
                # patchset number jumped by more than 1, a newer patchset was
                # uploaded mid-iteration and must be evaluated on the next pass.
                rebase_step.presentation.step_text = (
                    f"rebased unexpected patchset (got {new_patchset}, expected "
                    f"{expected_patchset}), skipping"
                )
                return False
        self._rebased_revisions[revision] = new_revision
        if not new_revision:
            rebase_step.presentation.step_text = "rebased, new revision unknown"
        return True

    def cq_config_for_change(
        self,
        gerrit_host: str,
        change: Change,
        project: str,
        cq_config_name: str = "",
        *,
        cache_unmatched: bool = True,
    ) -> CQConfigInfo | None:
        """Returns CQ config group settings for `change`, or None if unmatched.

        Args:
            gerrit_host: Gerrit host of `change`.
            change: Gerrit change info dict (`_number`, `project`, `branch`).
            project: LUCI project whose CQ config to check.
            cq_config_name: CQ config filename (defaults to `cv.CONFIG_FILE`).
            cache_unmatched: When True, cache unmatched/failed lookups per
                change for the rest of the build. Fail-closed callers pass
                False so transient lookup errors retry on later iterations.
        """
        cq_config_name = cq_config_name or self.m.cv.CONFIG_FILE
        branch = self.m.url.unquote(change.get("branch", "main")).removeprefix(
            "refs/heads/"
        )
        # `luci-cv match-config` validates the entire config on every call,
        # which takes ~30s on bots for large configs. The matching config group
        # only depends on the change's repo and branch, so share the result
        # with all other changes on the same branch.
        branch_key = CQConfigKey(
            gerrit_host=gerrit_host,
            repo=change["project"],
            branch=branch,
            project=project,
            cq_config_name=cq_config_name,
        )
        if branch_key in self._cq_config_cache:
            return self._cq_config_cache[branch_key]
        # Failed or unmatched lookups are remembered per change rather than per
        # branch, so that a transient failure doesn't disable tree status
        # checks for every change on the branch for the rest of the build.
        # `match_config` returns None in both cases, so they can't be told
        # apart. Callers that fail closed on None pass `cache_unmatched=False`
        # so transient failures retry on subsequent iterations.
        change_key = (branch_key, change["_number"])
        if cache_unmatched and change_key in self._unmatched_changes:
            return None

        try:
            group = self._match_cq_config_group(
                gerrit_host, change["_number"], project, cq_config_name
            )
        except self.m.step.StepFailure:
            group = None
        if not group:
            if cache_unmatched:
                self._unmatched_changes.add(change_key)
            return None

        tree_name = None
        if (
            group.verifiers.HasField("tree_status")
            and group.verifiers.tree_status.tree_name
        ):
            tree_name = group.verifiers.tree_status.tree_name
        disable_reuse_footers = set()
        for builder in group.verifiers.tryjob.builders:
            disable_reuse_footers.update(builder.disable_reuse_footers)

        result = CQConfigInfo(
            tree_name=tree_name,
            disable_reuse_footers=frozenset(disable_reuse_footers),
        )
        self._cq_config_cache[branch_key] = result
        return result

    def _match_cq_config_group(
        self, gerrit_host: str, change_num: int, project: str, cq_config_name: str
    ) -> cq_config_pb2.ConfigGroup | None:
        """Returns the CQ config group matching a change, if any."""
        group_name = self.m.change_verifier.match_config(
            gerrit_host,
            change_num,
            project=project,
            config_name=cq_config_name,
        )
        # TODO: b/352739671 - If group_name is None, we're not looking at the
        # right project. In that case, we shouldn't CQ+2. Let another
        # auto-submit builder running in the correct project CQ+2, where it will
        # have access to the correct commit-queue.cfg. That way we don't CQ+2 a
        # change when that change's repo has a closed tree. For now, just CQ+2
        # anyway.
        if group_name is None:
            return None
        cfg = self.m.luci_config.commit_queue(
            project=project,
            config_name=cq_config_name,
            allow_unknown_fields=True,
        )

        # In recipe tests that don't mock `match-config`, `match_config`
        # returns its built-in default ("chromium-src"); fall back to the
        # first group so tests don't have to mock `match-config`.
        default = (
            cfg.config_groups[0]
            if self._test_data.enabled
            and group_name == "chromium-src"
            and cfg.config_groups
            else None
        )
        return next((g for g in cfg.config_groups if g.name == group_name), default)

    def get_tree_status(
        self,
        tree_name: str | None,
        cache: TreeStatusCache,
    ) -> tree_status_api.TreeStatus | None:
        """Returns the current `TreeStatus` for `tree_name`, cached in `cache`.

        Returns None if `tree_name` is empty or None.
        """
        if not tree_name:
            return None

        if tree_name not in cache:
            cache[tree_name] = self.m.tree_status.get(tree_name)

        return cache[tree_name]

    def _label_approved_time(
        self, change: Change, label: str, value: int = 1
    ) -> datetime.datetime | None:
        vote = change.get("labels", {}).get(label, {}).get("approved")
        if not vote:
            return None
        found = self._label_vote_message(change, vote, label, value=value)
        if found is None:
            return None
        return self._parse_gerrit_timestamp(found[0].get("date", ""))

    def _change_author(self, change: Change, auto_submit_label: str) -> int | None:
        return change.get("owner", {}).get("_account_id") or self._auto_submit_approver(
            change, auto_submit_label
        )

    def _ready_time(self, change: Change, auto_submit_label: str) -> datetime.datetime:
        # `_label_vote_message` matches `^Patch Set N:` messages; votes applied
        # at push time (`Uploaded patch set N: ...`) are not matched and fall
        # back to the other label's timestamp or `change["updated"]`.
        times = [
            ts
            for label, value in ((auto_submit_label, 1), ("Code-Review", 2))
            if (ts := self._label_approved_time(change, label, value=value)) is not None
        ]
        if times:
            return max(times)
        return (
            self._parse_gerrit_timestamp(change.get("updated", ""))
            or datetime.datetime.min
        )

    def _order_changes(
        self,
        changes: Sequence[Change],
        gerrit_host: str,
        auto_submit_label: str,
        max_per_author_per_round: int,
        now: datetime.datetime,
        host_state: state_pb.HostState,
        max_attempts: int,
    ) -> list[Change]:
        # Ordinary auto-submit votes go first so takeovers can't delay them.
        # Every CQ+2 change here is a takeover candidate, since the
        # auto-submit query excludes changes that already have a CQ vote.
        ordinary = [c for c in changes if not self._cq_plus_two_votes(c)]
        takeovers = [c for c in changes if self._cq_plus_two_votes(c)]
        if max_per_author_per_round <= 0:
            return ordinary + takeovers

        # Keep changes that cannot be submitted right now (in retry backoff,
        # maxed out on attempts, or already known to have merge conflicts) out
        # of the round-robin turns so they cannot consume an author's slot
        # ahead of healthy CLs.
        ready_ordinary = []
        deferred_ordinary = []
        for change in ordinary:
            rev = change["current_revision"]
            if self._mergeability_cache.get(rev) is False:
                deferred_ordinary.append(change)
                continue
            if rev in host_state.change_states:
                cs = host_state.change_states[rev]
                if cs.submit_attempts >= max_attempts or self._in_backoff(now, cs):
                    deferred_ordinary.append(change)
                    continue
            ready_ordinary.append(change)

        ready_ordinary.sort(
            key=lambda c: (self._ready_time(c, auto_submit_label), c["_number"])
        )
        by_author: dict[tuple[str, int | None], collections.deque[Change]] = (
            collections.defaultdict(collections.deque)
        )
        for change in ready_ordinary:
            author_key = (gerrit_host, self._change_author(change, auto_submit_label))
            by_author[author_key].append(change)
        # Rotate authors across iterations by sorting on the sequence of their
        # last completed turn (0 for authors not yet served), breaking ties by
        # their oldest ready change (preserved by `by_author` insertion order).
        authors = sorted(
            by_author.keys(),
            key=lambda a: self._author_last_served.get(a, 0),
        )
        ordered = []
        queues = [
            (
                by_author[a],
                max_per_author_per_round - self._author_turn_submits.get(a, 0),
            )
            for a in authors
        ]
        while queues:
            next_queues = []
            for queue, turn_quota in queues:
                for _ in range(max(turn_quota, 1)):
                    if queue:
                        ordered.append(queue.popleft())
                if queue:
                    next_queues.append((queue, max_per_author_per_round))
            queues = next_queues
        return ordered + deferred_ordinary + takeovers

    def _record_author_submit(
        self,
        gerrit_host: str,
        change: Change,
        auto_submit_label: str,
        max_per_author_per_round: int,
    ) -> None:
        if max_per_author_per_round <= 0:
            return
        author_key = (gerrit_host, self._change_author(change, auto_submit_label))
        submits = self._author_turn_submits.get(author_key, 0) + 1
        if submits >= max_per_author_per_round:
            self._round_robin_seq += 1
            self._author_last_served[author_key] = self._round_robin_seq
            self._author_turn_submits[author_key] = 0
        else:
            self._author_turn_submits[author_key] = submits

    def submit(
        self,
        project: str,
        cq_config_name: str,
        gerrit_host: str,
        now: datetime.datetime,
        host_state: state_pb.HostState,
        changes: Sequence[Change],
        max_attempts: int,
        tree_status_cache: TreeStatusCache,
        auto_submit_label: str,
        dry_run: bool,
        presubmit_verified_label: str,
        reuse_exempt_builders: frozenset[str] = frozenset(),
        max_submits_per_author_per_round: int = 0,
    ) -> list[Change]:
        submitted_changes = []
        changes = self._order_changes(
            changes,
            gerrit_host=gerrit_host,
            auto_submit_label=auto_submit_label,
            max_per_author_per_round=max_submits_per_author_per_round,
            now=now,
            host_state=host_state,
            max_attempts=max_attempts,
        )
        for change in changes:
            with self.m.step.nest(str(change["_number"])) as presentation:
                current_rev = change["current_revision"]
                change_state = host_state.change_states[current_rev]
                change_state.last_seen_time.FromDatetime(now)
                cq_votes = self._cq_plus_two_votes(change)
                has_cq = bool(cq_votes)

                # Checked before anything that costs an RPC, so a large batch
                # of CQ+2 changes doesn't hold up the rest of the iteration.
                if has_cq and self._takeovers_remaining <= 0:
                    presentation.step_text = (
                        "takeover limit for this iteration reached, skipping"
                    )
                    continue

                if (
                    not has_cq
                    and self._submits_remaining is not None
                    and self._submits_remaining <= 0
                ):
                    presentation.step_text = (
                        "submit limit for this iteration reached, skipping"
                    )
                    continue

                if change_state.submit_attempts >= max_attempts:
                    if self._auto_submit_approver(change, auto_submit_label) is None:
                        # The change is only eligible via the CQ+2 +
                        # Presubmit-Verified quota bypass path, so there's no
                        # auto-submit vote to remove. Stop taking over the
                        # change and let the user's own CQ vote proceed under
                        # their quota; state is retained so we don't keep
                        # retrying this revision.
                        presentation.step_text = (
                            "exceeded max attempts, no auto-submit vote to unset"
                        )
                        continue
                    presentation.step_text = "exceeded max attempts"
                    success = self._unset_auto_submit(
                        gerrit_host,
                        change,
                        auto_submit_label,
                        message=(
                            f"Presubmit failed {max_attempts} times in a row, removing "
                            f"{auto_submit_label}+1. You may re-apply "
                            f"{auto_submit_label}+1 to retry auto-submit."
                        ),
                    )
                    if success:
                        # Remove this change from the persisted state, so that
                        # if the CL owner re-adds the auto-submit label it will
                        # immediately start retrying again.
                        del host_state.change_states[current_rev]
                    continue

                # quota_bypass_attempted limits a revision to one backoff
                # exemption. Once spent, a change that still needs a takeover is
                # throttled by the ordinary retry schedule rather than jumping
                # the queue on every iteration.
                may_take_over_quota = has_cq and not change_state.quota_bypass_attempted
                in_backoff = self._in_backoff(now, change_state)
                if in_backoff and not may_take_over_quota:
                    self.m.step.empty("last attempt too recent, do not submit")
                    presentation.step_text = "waiting for next retry"
                    continue

                if not self.attempt_conflict_resolution(
                    current_rev, change, gerrit_host, dry_run
                ):
                    # If automatic merge conflict resolution fails, that means
                    # there's a true merge conflict that must be resolved
                    # manually by the change owner.
                    presentation.step_text = "merge conflict"
                    continue

                # Note that if `attempt_conflict_resolution` rebased the
                # change, `change` itself remains the pre-rebase snapshot for
                # the rest of this pass.
                cq_config = self.cq_config_for_change(
                    gerrit_host,
                    change,
                    project,
                    cq_config_name,
                )
                tree_name = cq_config.tree_name if cq_config is not None else None
                disable_reuse_footers = (
                    cq_config.disable_reuse_footers
                    if cq_config is not None
                    else frozenset()
                )
                tree_status = self.get_tree_status(tree_name, tree_status_cache)

                if has_cq:
                    if not self._cq_votes_identifiable(cq_votes):
                        presentation.step_text = (
                            "CQ+2 voter identity unavailable, skipping"
                        )
                        continue
                    if self._is_cq_set_by_auto_submit(cq_votes):
                        presentation.step_text = (
                            "CQ+2 already set by auto-submit, skipping"
                        )
                        continue
                    pv = self._presubmit_verified_state(
                        change,
                        now,
                        presubmit_verified_label=presubmit_verified_label,
                        disable_reuse_footers=disable_reuse_footers,
                    )
                    # The vote message can't date a re-run: Gerrit drops repeat
                    # votes. Let CV's tryjob ages decide, and without
                    # Presubmit-Verified check if failed tryjobs passed on rerun;
                    # see `rerun_tryjobs_reason`. Both apply only to runs CV says
                    # are waiting on quota.
                    may_verify_via_cv = (
                        pv is PresubmitVerified.STALE and self._has_quota_notice(change)
                    )
                    may_have_rerun_tryjobs = (
                        pv is PresubmitVerified.NONE and self._has_quota_notice(change)
                    )
                    if (
                        pv is not PresubmitVerified.FRESH
                        and not may_verify_via_cv
                        and not may_have_rerun_tryjobs
                    ):
                        presentation.step_text = "CQ+2 set by user but Presubmit-Verified missing/expired, skipping"
                        continue
                    try:
                        runs = self._search_cv_runs(project, gerrit_host, change)
                    except self.m.step.StepFailure:
                        # Treating an unreachable CV as "not waiting" would make
                        # a dead feature look like it is working, so say so.
                        presentation.step_text = (
                            "could not reach CV to check quota, skipping"
                        )
                        continue
                    if not self._is_waiting_on_quota(runs):
                        presentation.step_text = (
                            "CQ+2 set by user but not waiting on quota, skipping"
                        )
                        continue
                    if self._should_check_verified_tryjobs(pv, runs):
                        reason, _ = self.unusable_tryjobs_reason(
                            now,
                            change,
                            runs,
                            disable_reuse_footers=disable_reuse_footers,
                            check_mode_allowlist=True,
                            reuse_exempt_builders=reuse_exempt_builders,
                        )
                        verified_by = "Presubmit-Verified"
                    else:
                        reason = self.rerun_tryjobs_reason(
                            now,
                            gerrit_host,
                            change,
                            runs,
                            disable_reuse_footers=disable_reuse_footers,
                            reuse_exempt_builders=reuse_exempt_builders,
                        )
                        verified_by = "failed tryjobs rerun and passed"
                    if reason:
                        if in_backoff and reason not in (
                            "could not look up Presubmit-Verified tryjobs",
                            "could not look up rerun tryjobs",
                        ):
                            # While the pending run waits on quota, tryjobs will
                            # not become younger and no new CV run can finish,
                            # so spend the backoff exemption rather than
                            # re-querying CV and Buildbucket every 30s.
                            change_state.quota_bypass_attempted = True
                        presentation.step_text = f"{reason}, skipping"
                        continue
                    presentation.step_text = (
                        f"waiting on quota with {verified_by}, taking over as bot"
                    )
                    bypass_quota = True
                else:
                    bypass_quota = False

                # Safe only because every takeover check above skips the change
                # on failure, so anything still in backoff here is CV-confirmed.
                backoff_waived = in_backoff and bypass_quota

                if not self.can_try_submit(
                    change_state,
                    tree_status,
                    backoff_waived=backoff_waived,
                    bypass_quota=bypass_quota,
                ):
                    presentation.step_text = "waiting for next retry"
                    continue

                if (
                    not bypass_quota
                    and self._auto_submit_approver(change, auto_submit_label) is None
                ):
                    # Voting would send on_behalf_of=None and make the bot the
                    # CQ+2 author, taking the vote away from the change owner.
                    presentation.step_text = (
                        "no auto-submit approver and no quota bypass, skipping"
                    )
                    continue

                # Recorded only once the change has cleared every gate, so a
                # closed tree does not silently consume the one exemption this
                # revision gets.
                if bypass_quota:
                    change_state.quota_bypass_attempted = True
                    self._takeovers_remaining -= 1

                voted = True
                if dry_run:
                    self.m.step.empty("dry run, skipping submit")
                else:
                    result = self._set_commit_queue(
                        gerrit_host,
                        change,
                        auto_submit_label,
                        bypass_quota=bypass_quota,
                    )
                    if result is SetCQResult.PERMISSION_DENIED:
                        presentation.step_text = (
                            "auto-submit voter lacks Commit-Queue+2 permission"
                        )
                        success = self._unset_auto_submit(
                            gerrit_host,
                            change,
                            auto_submit_label,
                            message=(
                                f"Removing {auto_submit_label}+1 because the user who "
                                "applied it does not have Commit-Queue+2 permission on "
                                "this branch. Ask someone with Commit-Queue+2 "
                                f"permission to apply {auto_submit_label}+1 or "
                                "Commit-Queue+2."
                            ),
                        )
                        if success:
                            del host_state.change_states[current_rev]
                            continue
                        voted = False
                    elif result is SetCQResult.FAILED:
                        # Failed to set CQ+2 for some reason, likely transient.
                        voted = False

                # Recorded even when the vote failed. Leaving submit_attempts at
                # 0 would keep the backoff switched off, so the vote would be
                # retried every 30 seconds.
                change_state.submit_attempts += 1
                change_state.last_action_time.FromDatetime(now)
                if not voted:
                    continue
                if not bypass_quota:
                    if self._submits_remaining is not None:
                        self._submits_remaining -= 1
                    self._record_author_submit(
                        gerrit_host,
                        change,
                        auto_submit_label,
                        max_submits_per_author_per_round,
                    )
                submitted_changes.append(change)

        # State is keyed by revision so that a new patchset uploaded by the
        # author starts with a clean slate. A patchset created by our own
        # rebase is not new work, though, so copy the final retry state of any
        # rebased change seen in this pass to the new revision. Using `.get`
        # (and keeping the old revision's entry until `filter_state` drops it
        # after a day) means that if a later iteration reads a stale Gerrit
        # index and still reports `old_rev`, any state update on `old_rev` is
        # copied to `new_rev` too; once the index catches up and reports
        # `new_rev`, `old_rev` is no longer in `changes` so `new_rev` is not
        # overwritten.
        for change in changes:
            old_rev = change["current_revision"]
            if new_rev := self._rebased_revisions.get(old_rev):
                host_state.change_states[new_rev].CopyFrom(
                    host_state.change_states[old_rev]
                )

        return submitted_changes

    def process_host(
        self,
        project: str,
        cq_config_name: str,
        gerrit_host: str,
        auto_submit_label: str,
        max_attempts: int,
        dry_run: bool,
        host_state: state_pb.HostState,
        results: dict[str, list[str]],
        tree_status_cache: TreeStatusCache,
        presubmit_verified_label: str,
        reuse_exempt_builders: frozenset[str] = frozenset(),
        max_submits_per_author_per_round: int = 0,
    ) -> list[Change]:
        now = self.m.time.utcnow()
        changes = None
        with self.m.step.nest("get eligible") as presentation:
            changes = self.get_eligible_changes(
                gerrit_host,
                auto_submit_label,
                presubmit_verified_label,
                now=now,
            )
            if not changes:
                presentation.step_text = "\nno eligible changes."

        if changes:
            with self.m.step.nest("cq") as presentation:
                # Attempt to submit all the changes we found.
                changes = self.submit(
                    project=project,
                    cq_config_name=cq_config_name,
                    gerrit_host=gerrit_host,
                    now=now,
                    host_state=host_state,
                    changes=changes,
                    max_attempts=max_attempts,
                    tree_status_cache=tree_status_cache,
                    auto_submit_label=auto_submit_label,
                    dry_run=dry_run,
                    presubmit_verified_label=presubmit_verified_label,
                    reuse_exempt_builders=reuse_exempt_builders,
                    max_submits_per_author_per_round=max_submits_per_author_per_round,
                )
                # Drop all state for changes that are no longer eligible
                # (e.g. because they've been submitted).
                self.filter_state(now, host_state)

        if changes:
            results[gerrit_host].extend(
                self._get_change_url(gerrit_host, change) for change in changes
            )

        return changes

    def summary(
        self,
        opts: options_pb.Options,
        results: dict[str, list[str]],
    ) -> str:
        summary = []
        for host, change_results in results.items():
            summary.append(host)
            if opts.repeat_duration_seconds:
                summary.append(f"  {len(change_results)} CLs")
            else:
                summary.extend(f"  {x}" for x in change_results)
                summary.append("")

        return "\n".join(summary)

    def __call__(self, opts: options_pb.Options, dry_run: bool) -> result_pb2.RawResult:
        raw_state = self.m.builder_state.fetch_previous_state()
        state = json_format.ParseDict(
            raw_state,
            state_pb.BuilderState(),
            ignore_unknown_fields=True,
        )

        results = collections.defaultdict(list)

        finish_time = self.m.time.time() + opts.repeat_duration_seconds

        try:
            for i in itertools.count():
                if opts.repeat_duration_seconds:
                    ctx = self.m.step.nest(str(i))
                else:
                    ctx = contextlib.nullcontext()
                with ctx as presentation:
                    submitted_changes = self._one_iteration(
                        opts, state, dry_run, results
                    )
                    if presentation and submitted_changes:
                        presentation.step_text = (
                            f"{pluralize('change', submitted_changes)} submitted"
                        )
                        for host, change in submitted_changes:
                            host_prefix = host.split("-review")[0]
                            presentation.links[f"{host_prefix}:{change['_number']}"] = (
                                self._get_change_url(host, change)
                            )

                interval = (
                    opts.poll_interval_seconds
                    if opts.poll_interval_seconds > 0
                    else DEFAULT_POLL_INTERVAL_SECONDS
                )
                if (
                    not opts.repeat_duration_seconds
                    or self.m.time.time() + interval > finish_time
                ):
                    break
                # Sleep between iterations to avoid overwhelming Gerrit with
                # requests.
                self.m.time.sleep(interval)
        finally:
            self.m.builder_state.save(
                json_format.MessageToDict(state, preserving_proto_field_name=True)
            )

        return result_pb2.RawResult(
            summary_markdown=self.summary(opts, results),
            status=common_pb2.SUCCESS,
        )

    def _one_iteration(
        self,
        opts: options_pb.Options,
        state: state_pb.BuilderState,
        dry_run: bool,
        results: dict[str, list[str]],
    ) -> list[tuple[str, Change]]:
        max_attempts = opts.max_attempts or DEFAULT_MAX_ATTEMPTS

        # Process hosts in a random order so if there's a problem with ACLs for one of
        # them we won't starve the other hosts.
        host_configs = list(opts.host_configs)
        self.m.random.shuffle(host_configs)

        self._takeovers_remaining = (
            0
            if opts.disable_quota_takeover
            else (
                opts.max_takeovers_per_iteration or DEFAULT_MAX_TAKEOVERS_PER_ITERATION
            )
        )
        self._submits_remaining = (
            opts.max_submits_per_iteration
            if opts.max_submits_per_iteration > 0
            else None
        )

        reuse_exempt_builders = frozenset(opts.reuse_exempt_builders)

        submitted_changes = []
        for host_config in host_configs:
            gerrit_host = host_config.gerrit_host or "fuchsia-review.googlesource.com"
            auto_submit_label = host_config.auto_submit_label or "Fuchsia-Auto-Submit"
            presubmit_verified_label = (
                ""
                if opts.disable_quota_takeover
                else (host_config.presubmit_verified_label or "Presubmit-Verified")
            )

            if len(opts.host_configs) == 1:
                ctx = contextlib.nullcontext()
            else:
                ctx = self.m.step.nest(gerrit_host.split("-review")[0])

            with ctx as host_presentation:
                host_state = state.host_states[gerrit_host]

                # Retrieve each tree status at most once per iteration.
                tree_status_cache = {}

                changes = self.process_host(
                    project=(opts.project or self.m.buildbucket.build.builder.project),
                    cq_config_name=opts.cq_config_name or self.m.cv.CONFIG_FILE,
                    gerrit_host=gerrit_host,
                    auto_submit_label=auto_submit_label,
                    max_attempts=max_attempts,
                    dry_run=dry_run,
                    host_state=host_state,
                    results=results,
                    tree_status_cache=tree_status_cache,
                    presubmit_verified_label=presubmit_verified_label,
                    reuse_exempt_builders=reuse_exempt_builders,
                    max_submits_per_author_per_round=(
                        opts.max_submits_per_author_per_round
                    ),
                )
                submitted_changes.extend((gerrit_host, c) for c in changes)

                if host_presentation and changes:
                    host_presentation.step_text = (
                        f"{pluralize('change', changes)} submitted"
                    )
                    for change in changes:
                        host_presentation.links[str(change["_number"])] = (
                            self._get_change_url(gerrit_host, change)
                        )

        return submitted_changes
