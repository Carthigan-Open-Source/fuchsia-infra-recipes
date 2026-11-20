# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import contextlib
import datetime
import enum
import functools
import itertools
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, TypedDict

from google.protobuf import json_format

from recipe_engine import recipe_api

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
    from . import DEPS

# Timeout for Gerrit API operations.
GERRIT_TIMEOUT = datetime.timedelta(minutes=2)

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

# Text of the message CV posts when a run is waiting on the triggering user's
# quota. Used only to narrow which changes without Presubmit-Verified are worth
# a CV lookup; CV itself is still asked whether the run is pending.
QUOTA_EXHAUSTED_NOTICE = "has exhausted their run quota"

TRIVIAL_CHANGE_KINDS = frozenset(
    {
        "TRIVIAL_REBASE",
        "TRIVIAL_REBASE_WITH_MESSAGE_UPDATE",
        "NO_CODE_CHANGE",
        "NO_CHANGE",
    }
)


# The return type of api.gerrit.change.change_details().
class Change(TypedDict):
    _number: int
    id: str
    project: str
    current_revision: str


TreeStatusCache = dict[str, tree_status_api.TreeStatus]


# How many quota takeovers one iteration may make, across all hosts, unless
# overridden by `Options.max_takeovers_per_iteration`.
DEFAULT_MAX_TAKEOVERS_PER_ITERATION = 10


class PresubmitVerified(enum.Enum):
    NONE = enum.auto()  # no usable vote, or it doesn't apply to the current patchset
    STALE = enum.auto()  # applies to the current patchset, but its message is > 23h old
    FRESH = enum.auto()  # applies and the message is recent


class GerritAutoSubmitApi(recipe_api.RecipeApi):
    """Implements a builder that auto-submits CLs.

    Gerrit project.config permissions required by service accounts that use this
    module's `__call__` method:
      - label-Commit-Queue
      - labelAs-Commit-Queue, with a range that includes 0: the quota takeover
        clears the triggering user's vote by setting 0 on their behalf, and
        Gerrit range-checks 0 for on-behalf-of votes even though it always
        permits 0 for a caller's own vote.
      - labelAs-Fuchsia-Auto-Submit (or whatever auto-submit label you use)
      - rebase
    """

    m: DEPS

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Cache mergeability results in memory instead of in builder state so
        # that trivial rebases get retried on every new auto-submit build in
        # case a previous failure was spurious, e.g. failed due to a Gerrit
        # outage or some other reason besides a merge conflict.
        self._mergeability_cache = {}
        # Maps a revision that auto-submit rebased in this build to the
        # revision of the patchset the rebase created, so that `submit` can
        # copy the old revision's retry state over to the new one, and callers
        # like `gerrit_dependency_satisfy` can detect when a change was rebased.
        self.rebased_revisions: dict[str, str] = {}
        # Quota takeovers still allowed in the current iteration (shared across
        # all hosts), and active bot-voted CQ+2 runs seen so far in the
        # iteration per CQ config group. Both are reset by `_one_iteration`.
        self._takeovers_remaining = 0
        self._bot_runs: collections.Counter[str | None] = collections.Counter()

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
    ) -> tuple[dict, int] | None:
        """Returns the message recording `vote` on `label`, and its patchset.

        The vote object itself cannot say when the vote was cast: the
        `luci gerrit` CLI unmarshals Gerrit's response through a struct that
        models only the account fields and `value`, so `date` is dropped
        before the recipe ever sees it. Messages survive that round trip.

        The match is anchored to Gerrit's own "Patch Set N: <label>+1" vote
        notification, and confined to that first line. Gerrit posts two other
        kinds of notice that also contain "<label>+1" but are not votes:
        "Outdated Votes" when a new patchset invalidates a vote, and "Copied
        Votes" when a new patchset satisfies the label's copy condition. Both
        list the label below a blank line and report the newest patchset, so
        a bare substring search would date a vote to a patchset it was never
        cast on. Confining the match to the first line also stops text quoted
        in a reply body from counting as a vote.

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
            rf"^Patch Set (\d+):.*(?<![-\w]){re.escape(label)}\+1"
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

    def _is_presubmit_verified_reusable(
        self,
        change: Change,
        applied_patchset: int,
        disable_reuse_footers: frozenset[str],
    ) -> bool:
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

            if not self._is_presubmit_verified_reusable(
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
        project: str | None = None,
        cq_config_name: str = "",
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
        changes = self.m.gerrit.change_query(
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
            test_data=self.m.json.test_api.output([]),
        ).json.output

        eligible_changes = []
        for change in changes:
            with self.m.step.nest(
                f"get details for {change['_number']}"
            ) as presentation:
                cq_votes = self._cq_plus_two_votes(change)
                if self._cq_votes_identifiable(
                    cq_votes
                ) and self._is_cq_set_by_auto_submit(cq_votes):
                    group_name, _, _, _ = self._cq_config_for_change(
                        gerrit_host,
                        change["_number"],
                        project or self.m.buildbucket.build.builder.project,
                        cq_config_name or self.m.cv.CONFIG_FILE,
                    )
                    self._bot_runs[group_name] += 1
                change_id = self.m.url.unquote(change["id"])

                other_changes_info = self.m.gerrit.unsubmitted_changes_in_stack(
                    "find dependent changes",
                    change_id,
                    query_params=["NON_VISIBLE_CHANGES"],
                    host=gerrit_host,
                    max_attempts=3,
                    timeout=GERRIT_TIMEOUT,
                ).json.output

                if (
                    len(other_changes_info["changes"]) > 1
                    or other_changes_info.get("non_visible_changes", 0) != 0
                ):
                    status = "found dependent changes, not submitting"
                    self.m.step.empty(status)
                    presentation.step_summary_text = status
                    continue

                status = "eligible"
                self.m.step.empty(status)
                presentation.step_summary_text = status
                eligible_changes.append(change)
        return eligible_changes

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
        # A PENDING run is one CV has accepted but not started, i.e. queued
        # behind the triggering user's quota.
        return bool(runs) and runs[0].status == run_pb.Run.PENDING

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
            and not self._is_presubmit_verified_reusable(
                change, run.cls[0].patchset, disable_reuse_footers
            )
        ):
            return None
        return run

    def unusable_tryjobs_reason(
        self,
        now: datetime.datetime,
        change: Change,
        runs: Sequence[run_pb.Run],
        disable_reuse_footers: frozenset[str] = frozenset(),
        max_age: datetime.timedelta = MAX_VERIFIED_TRYJOB_AGE,
    ) -> tuple[str | None, datetime.timedelta | None]:
        """Checks whether the latest passing run's tryjobs can be relied on.

        Returns why they can't, or None if they are no older than `max_age`,
        along with the age of the oldest tryjob if it could be determined.
        """
        passing_run = self._latest_passing_full_run(change, runs, disable_reuse_footers)
        if passing_run is not None:
            # If any critical builder has tryjob reuse disabled in CQ config
            # (e.g. to invalidate build caches), CV will never reuse its build on
            # subsequent runs and will always trigger a fresh build.
            critical = [inv for inv in passing_run.tryjob_invocations if inv.critical]
            if any(inv.builder_config.disable_reuse for inv in critical):
                return "passing CV run has tryjobs CV never reuses", None

        try:
            tryjob_age = self._verified_tryjob_age(now, change, passing_run)
        except self.m.step.StepFailure:
            return "could not look up Presubmit-Verified tryjobs", None
        if tryjob_age is None:
            return "could not date Presubmit-Verified tryjobs", None
        if tryjob_age > max_age:
            return "Presubmit-Verified tryjobs too old to reuse", tryjob_age
        return None, tryjob_age

    def _verified_tryjob_age(
        self,
        now: datetime.datetime,
        change: Change,
        passing_run: run_pb.Run | None,
    ) -> datetime.timedelta | None:
        """Returns the age of the oldest individual tryjob reused by `passing_run`.

        A passing CV run may be composed of both freshly run tryjobs and tryjobs
        reused from earlier attempts. Because CV refuses to reuse any tryjob older
        than 24 hours, the oldest tryjob in the run bounds whether CV can reuse the
        run's results on a subsequent CQ attempt.

        Returns None if `passing_run` is None or tryjob creation times cannot be
        determined.

        Raises StepFailure if Buildbucket cannot be reached.
        """
        if passing_run is None:
            return None
        critical = [inv for inv in passing_run.tryjob_invocations if inv.critical]
        if not critical:
            # CV skips launching critical tryjobs on e.g. No-Try: true reverts,
            # so there are no critical builds that could expire in Buildbucket.
            if not passing_run.HasField("create_time"):
                return None
            return now - passing_run.create_time.ToDatetime()
        # Only critical tryjobs decide whether a run passes. The first attempt
        # is the latest, and for a reused attempt it names the reused build.
        build_ids = [
            inv.attempts[0].result.buildbucket.id for inv in critical if inv.attempts
        ]
        if not build_ids:
            return None
        create_times = self._tryjob_create_times(change, build_ids)
        if create_times is None:
            return None
        return now - min(create_times)

    def _tryjob_create_times(
        self, change: Change, build_ids: Sequence[int]
    ) -> list[datetime.datetime] | None:
        """Returns the creation times of `build_ids`, or None if any is undated.

        Raises StepFailure if Buildbucket cannot be reached.
        """
        if not build_ids:
            return []
        builds = self.m.buildbucket.get_multi(
            build_ids,
            step_name=f"get tryjobs for {change['_number']}",
            fields=frozenset({"id", "create_time"}),
        )
        create_times = []
        for build_id in build_ids:
            build = builds.get(build_id)
            if build is None or not build.HasField("create_time"):
                return None
            create_times.append(build.create_time.ToDatetime())
        return create_times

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
    ) -> build_pb2.Build | None:
        """Returns a successful build of `builder` on any of `patchsets`.

        CV searches Buildbucket for builds of the CL it didn't launch itself,
        e.g. ones rerun from Gerrit, and reuses a successful one. Only builds
        created after `since` are considered.

        Raises StepFailure if Buildbucket cannot be reached.
        """
        for patchset in patchsets:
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
                limit=1,
                step_name=f"find passing rerun of {builder.builder} on patchset {patchset}",
                fields=frozenset({"id", "create_time"}),
            )
            if builds:
                return builds[0]
        return None

    def rerun_tryjobs_reason(
        self,
        now: datetime.datetime,
        gerrit_host: str,
        change: Change,
        runs: Sequence[run_pb.Run],
        disable_reuse_footers: frozenset[str] = frozenset(),
        max_age: datetime.timedelta = MAX_VERIFIED_TRYJOB_AGE,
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
        if len(run.cls) != 1 or not self._is_presubmit_verified_reusable(
            change, run.cls[0].patchset, disable_reuse_footers
        ):
            return "failed CV run is not for the current patchset"

        critical = [inv for inv in run.tryjob_invocations if inv.critical]
        # CV relaunches these on every run, so a passing result says nothing
        # about how the bot's run will go.
        if any(inv.builder_config.disable_reuse for inv in critical):
            return "failed CV run has tryjobs CV never reuses"
        passed_build_ids = [
            inv.attempts[0].result.buildbucket.id
            for inv in critical
            if inv.status == tryjob_pb.TryjobStatus.SUCCEEDED and inv.attempts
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

        # Reruns must postdate the failed run, and be young enough for CV to
        # reuse; those that passed in the run are dated separately below.
        since = max(run.create_time.ToDatetime(), now - max_age)
        patchsets = range(run.cls[0].patchset, self._get_latest_patchset(change) + 1)
        try:
            for builder in builders:
                if not self._find_passing_rerun(
                    gerrit_host, change, builder, patchsets, since
                ):
                    return f"{builder.builder} has not passed since the failed run"
            create_times = self._tryjob_create_times(change, passed_build_ids)
        except self.m.step.StepFailure:
            return "could not look up rerun tryjobs"
        if create_times is None:
            return "could not date passing tryjobs"
        if create_times and now - min(create_times) > max_age:
            return "passing tryjobs too old to reuse"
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

    def _vote_commit_queue(
        self,
        gerrit_host: str,
        change: Change,
        name: str,
        value: int,
        on_behalf_of: int | None,
    ) -> None:
        self.m.gerrit.set_review(
            name=name,
            change_id=self.m.url.unquote(change["id"]),
            labels={"Commit-Queue": value},
            on_behalf_of=on_behalf_of,
            host=gerrit_host,
            notify="NONE",
            timeout=GERRIT_TIMEOUT,
        )

    def _restore_cq_votes(
        self, gerrit_host: str, change: Change, votes: Sequence[dict]
    ) -> None:
        for vote in votes:
            self._vote_commit_queue(
                gerrit_host,
                change,
                name=f"restore CQ+2 for {vote['email']}",
                value=2,
                on_behalf_of=vote["_account_id"],
            )

    def _take_over_commit_queue(self, gerrit_host: str, change: Change) -> bool:
        """Re-casts the existing CQ+2 as the bot so CV bills the bot's quota.

        CV picks the earliest max-value CQ vote as the trigger, so simply adding
        the bot's vote leaves the run billed to the original voter. Every
        existing +2 has to be cleared first, and the bot's vote must be the
        newest, or CV keeps the vote it already acted on.
        """
        cleared = []
        try:
            for vote in self._cq_plus_two_votes(change):
                self._vote_commit_queue(
                    gerrit_host,
                    change,
                    name=f"unset CQ+2 for {vote['email']}",
                    value=0,
                    on_behalf_of=vote["_account_id"],
                )
                cleared.append(vote)

            self._vote_commit_queue(
                gerrit_host, change, name="set CQ+2", value=2, on_behalf_of=None
            )
            return True
        except self.m.step.StepFailure:
            # Leaving the change with no CQ+2 would drop it out of the query that
            # finds it, so it would never be retried.
            self._restore_cq_votes(gerrit_host, change, cleared)
            return False

    def _set_commit_queue(
        self,
        gerrit_host: str,
        change: Change,
        auto_submit_label: str,
        bypass_quota: bool = False,
    ) -> bool:
        if bypass_quota:
            return self._take_over_commit_queue(gerrit_host, change)
        # Set CQ+2 on behalf of the auto-submit labeler so that CQ quota gets
        # counted against a human. Callers must ensure an approver exists; see
        # `submit`.
        try:
            self._vote_commit_queue(
                gerrit_host,
                change,
                name="set CQ+2",
                value=2,
                on_behalf_of=self._auto_submit_approver(change, auto_submit_label),
            )
            return True
        except self.m.step.StepFailure:
            return False

    def _unset_auto_submit(
        self, gerrit_host: str, change: Change, auto_submit_label: str, attempts: int
    ) -> bool:
        # Callers must only reach this for changes that actually have the
        # auto-submit label set; see `_auto_submit_approver`.
        account_id = self._auto_submit_approver(change, auto_submit_label)
        step = self.m.gerrit.set_review(
            name=f"unset {auto_submit_label}+1",
            change_id=self.m.url.unquote(change["id"]),
            message=(
                f"Presubmit failed {attempts} times in a row, removing "
                f"{auto_submit_label}+1. You may re-apply {auto_submit_label}+1 "
                "to retry auto-submit."
            ),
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
        if change_state.submit_attempts == 0:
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
                host=gerrit_host,
                max_attempts=3,
                timeout=GERRIT_TIMEOUT,
                test_data=self.m.json.test_api.output({"mergeable": True}),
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
        new_revision = (rebase_step.json.output or {}).get("current_revision")
        if new_revision:
            self.rebased_revisions[revision] = new_revision
        else:
            rebase_step.presentation.step_text = "rebased, new revision unknown"
        return True

    def _bot_run_limit(self, group: cq_config_pb2.ConfigGroup) -> int | None:
        """Returns the bot's max active CV runs in `group`, or None if unlimited."""
        bot = self.m.buildbucket.swarming_task_service_account
        if not bot:
            return None
        principal = f"user:{bot}"
        limit = next(
            (ul for ul in group.user_limits if principal in ul.principals),
            group.user_limit_default,
        )
        if not limit.HasField("run") or limit.run.max_active.unlimited:
            return None
        return limit.run.max_active.value or None

    @functools.cache
    def _cq_config_for_change(
        self, gerrit_host: str, change_id: int, project: str, cq_config_name: str, /
    ) -> tuple[str | None, str | None, frozenset[str], int | None]:
        try:
            group_name = self.m.change_verifier.match_config(
                gerrit_host,
                change_id,
                project=project,
                config_name=cq_config_name,
            )
            cfg = self.m.luci_config.commit_queue(
                project=project,
                config_name=cq_config_name,
                allow_unknown_fields=True,
            )
        except self.m.step.StepFailure:
            return None, None, frozenset(), None

        # TODO: b/352739671 - If group_name is None, we're not looking at the
        # right project. In that case, we shouldn't CQ+2. Let another
        # auto-submit builder running in the correct project CQ+2, where it will
        # have access to the correct commit-queue.cfg. That way we don't CQ+2 a
        # change when that change's repo has a closed tree. For now, just CQ+2
        # anyway.

        tree_name = None
        disable_reuse_footers = set()
        bot_run_limit = None

        if cfg:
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
            if group := next(
                (g for g in cfg.config_groups if g.name == group_name), default
            ):
                group_name = group.name
                if (
                    group.verifiers.HasField("tree_status")
                    and group.verifiers.tree_status.tree_name
                ):
                    tree_name = group.verifiers.tree_status.tree_name
                for builder in group.verifiers.tryjob.builders:
                    disable_reuse_footers.update(builder.disable_reuse_footers)
                bot_run_limit = self._bot_run_limit(group)

        return group_name, tree_name, frozenset(disable_reuse_footers), bot_run_limit

    def _tree_status(
        self,
        tree_name: str | None,
        cache: TreeStatusCache,
    ) -> tree_status_api.TreeStatus | None:
        if not tree_name:
            return None

        if tree_name not in cache:
            cache[tree_name] = self.m.tree_status.get(tree_name)

        return cache[tree_name]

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
    ) -> list[Change]:
        submitted_changes = []
        # Ordinary auto-submit votes go first so takeovers can't delay them.
        # Every CQ+2 change here is a takeover candidate, since the
        # auto-submit query excludes changes that already have a CQ vote.
        changes = sorted(changes, key=lambda c: bool(self._cq_plus_two_votes(c)))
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
                        gerrit_host, change, auto_submit_label, max_attempts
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
                group_name, tree_name, disable_reuse_footers, bot_run_limit = (
                    self._cq_config_for_change(
                        gerrit_host,
                        change["_number"],
                        project,
                        cq_config_name,
                    )
                )
                tree_status = self._tree_status(tree_name, tree_status_cache)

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
                    bot_runs = self._bot_runs[group_name]
                    if bot_run_limit is not None:
                        presentation.logs["bot_quota"] = f"{bot_runs}/{bot_run_limit}"
                        if bot_runs >= bot_run_limit:
                            presentation.step_text = (
                                f"bot quota exhausted ({bot_runs}/{bot_run_limit}),"
                                " skipping"
                            )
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
                        )
                        verified_by = "Presubmit-Verified"
                    else:
                        reason = self.rerun_tryjobs_reason(
                            now,
                            gerrit_host,
                            change,
                            runs,
                            disable_reuse_footers=disable_reuse_footers,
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
                    quota_suffix = (
                        f" ({bot_runs + 1}/{bot_run_limit})"
                        if bot_run_limit is not None
                        else ""
                    )
                    presentation.step_text = (
                        f"waiting on quota with {verified_by}, taking over as bot"
                        f"{quota_suffix}"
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
                elif not self._set_commit_queue(
                    gerrit_host,
                    change,
                    auto_submit_label,
                    bypass_quota=bypass_quota,
                ):
                    # Failed to set CQ+2 for some reason, likely transient.
                    voted = False

                # Recorded even when the vote failed. Leaving submit_attempts at
                # 0 would keep the backoff switched off, so the vote would be
                # retried every 30 seconds; for a takeover that means clearing
                # and restoring the user's CQ+2, which cancels and recreates
                # their CV run each time and sends it to the back of the quota
                # queue.
                change_state.submit_attempts += 1
                change_state.last_action_time.FromDatetime(now)
                if not voted:
                    continue
                if bypass_quota:
                    self._bot_runs[group_name] += 1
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
            if new_rev := self.rebased_revisions.get(old_rev):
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
    ) -> list[Change]:
        changes = None
        with self.m.step.nest("get eligible") as presentation:
            changes = self.get_eligible_changes(
                gerrit_host,
                auto_submit_label,
                presubmit_verified_label,
                project=project,
                cq_config_name=cq_config_name,
            )
            if not changes:
                presentation.step_text = "\nno eligible changes."

        if changes:
            with self.m.step.nest("cq") as presentation:
                now = self.m.time.utcnow()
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

                if not opts.repeat_duration_seconds or self.m.time.time() > finish_time:
                    break
                # Sleep between iterations to avoid overwhelming Gerrit with
                # requests.
                self.m.time.sleep(30)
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
            opts.max_takeovers_per_iteration or DEFAULT_MAX_TAKEOVERS_PER_ITERATION
        )
        self._bot_runs = collections.Counter()

        submitted_changes = []
        for host_config in host_configs:
            gerrit_host = host_config.gerrit_host or "fuchsia-review.googlesource.com"
            auto_submit_label = host_config.auto_submit_label or "Fuchsia-Auto-Submit"
            presubmit_verified_label = (
                host_config.presubmit_verified_label or "Presubmit-Verified"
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
