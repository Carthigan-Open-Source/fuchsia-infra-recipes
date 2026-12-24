# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import dataclasses
import datetime
import enum
import itertools
import re
import textwrap
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from google.protobuf import struct_pb2

from recipe_engine import (
    config_types,
    engine_types,
    recipe_api,
    recipe_test_api,
    step_data,
)

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb,
    builder_common as builder_common_pb,
    builds_service as builds_service_pb,
    common as common_pb,
)
from PB.recipe_engine import result
from PB.recipe_modules.fuchsia.auto_roller.options import Options

from RECIPE_MODULES.fuchsia.git import api as git_api

if TYPE_CHECKING:
    from . import DEPS, TEST_API

DEFAULT_UPSTREAM_REF = "main"

# The name of the link to the Gerrit change created for a roll. This is
# displayed in the CQ failure error message to help others understand where to
# look when debugging failed rolls.
GERRIT_LINK_NAME = "gerrit link"

# A substring of the message that CQ posts to CLs that pass the dry run.
START_MESSAGES = (
    "CV is trying the patch",
    "CQ is trying the patch",
)
PASSED_DRY_RUN_MESSAGES = (
    "Dry run: This CL passed the CQ dry run.",
    "This CL has passed the run",
)
FAILED_DRY_RUN_MESSAGES = (
    "Dry run: Failed builds",
    "This CL has failed the run",
)

# CQ's dry run update comment will be posted by a service account with this
# domain.
CQ_SERVICE_ACCOUNT_DOMAIN = "luci-project-accounts.iam.gserviceaccount.com"

# Status of Gerrit labels. See _is_cq_complete() for details.
LABEL_STATUSES = ("rejected", "approved", "disliked", "recommended")


class PresubmitResult(enum.Enum):
    """Represents the result of presubmit checks on the roll CL."""

    # Presubmit checks completed successfully.
    SUCCESS = 1

    # Presubmit checks failed.
    FAILURE = 2

    # Timed out waiting for presubmit checks to finish.
    TIMEOUT = 3

    # The CL was manually abandoned.
    ABANDONED = 4

    # The CL bypassed presubmit checks.
    SKIPPED = 5

    # The CQ result cannot be determined because the CQ label was removed but
    # the CQ Bot result comment was not posted. This applies to dry run mode
    # only.
    MISSING_CQ_COMMENT = 6

    # The CL was left for manual review, ignoring presubmit check results.
    LEFT_FOR_MANUAL_REVIEW = 7

    # Timed out waiting for CQ/CV to pick up the CL.
    CQ_START_TIMEOUT = 8


FAILURE_REASONS = {
    PresubmitResult.FAILURE: "presubmit failed",
    PresubmitResult.TIMEOUT: "auto-roller timeout",
    PresubmitResult.ABANDONED: "CL manually abandoned",
    PresubmitResult.CQ_START_TIMEOUT: "CQ did not start",
}


@dataclasses.dataclass
class _ChangeId:
    project: str
    branch: str
    id: str

    def __str__(self) -> str:
        return f"{self.project}~{self.branch}~{self.id}"


@dataclasses.dataclass(frozen=True)
class _CqPollResult:
    """Result of a single CQ status poll iteration."""

    presubmit_result: PresubmitResult | None
    # Whether CQ/CV activity was observed for the current patchset (a CQ
    # Buildbucket tryjob or a CV start message), or the CL already merged.
    cq_started: bool


# Represents the Gerrit change_details response format.
ChangeDetails = dict[str, Any]

# Type for `edits` arguments.
EditFunc = Callable[[], tuple[str, git_api.Author | None]]


@dataclasses.dataclass
class TryjobStatus:
    api: DEPS
    passed: dict[str, build_pb.Build] = dataclasses.field(default_factory=dict)
    failed: dict[str, build_pb.Build] = dataclasses.field(default_factory=dict)
    running: dict[str, build_pb.Build] = dataclasses.field(default_factory=dict)

    def _summary(self) -> str:
        def _create_part(
            name: str,
            builds: Mapping[str, build_pb.Build],
        ) -> list[str]:
            if not builds:
                return []
            plural = "" if len(builds) == 1 else "s"
            return [f"{len(builds)} {name} build{plural}"]

        return ", ".join(
            [
                *_create_part("failed", self.failed),
                *_create_part("running", self.running),
                *_create_part("passed", self.passed),
            ],
        )

    def present(
        self,
        show_failures_as_step_failures: bool,
        pres: engine_types.StepPresentation,
    ) -> None:
        pres.step_summary_text = self._summary()

        def present_build(
            name: str,
            build: build_pb.Build,
            *,
            summary: str,
            status: str = self.api.step.SUCCESS,
        ) -> None:
            build_pres = self.api.step.empty(
                name,
                status=status,
                raise_on_failure=False,
            ).presentation
            build_pres.links[str(build.id)] = self.api.buildbucket.build_url(
                build_id=build.id
            )
            build_pres.step_summary_text = summary
            if build.summary_markdown:
                build_pres.step_summary_text = build.summary_markdown

        failure_step_status = self.api.step.SUCCESS
        if show_failures_as_step_failures:
            failure_step_status = self.api.step.FAILURE

        for name, build in self.failed.items():
            present_build(name, build, summary="failed", status=failure_step_status)

        for i, (name, build) in enumerate(self.running.items()):
            if i + len(self.failed) > 10:
                self.api.step.empty(  # pragma: no cover
                    f"{len(self.running) - i} additional incomplete builds",
                )
                break  # pragma: no cover

            present_build(name, build, summary="incomplete")


@dataclasses.dataclass
class GerritChange:
    _api: DEPS
    id: _ChangeId
    upstream_ref: str
    dry_run: bool
    remote: str
    # project and host are computed from remote.
    project: str = dataclasses.field(init=False)
    host: str = dataclasses.field(init=False)
    number: int | None = None
    patchset: int | None = None
    presubmit_result: PresubmitResult | None = None
    is_reused: bool = False
    _last_seen_status: str = ""
    _revision: str = dataclasses.field(default="", init=False)
    tryjob_status: TryjobStatus | None = None

    def __post_init__(self) -> None:
        self.host = self._api.gerrit.host_from_remote_url(self.remote)
        self.project = self._api.gerrit.project_from_remote_url(self.remote)

    @property
    def url(self) -> str:
        """A link to the CL in the Gerrit UI.

        The URL is actually a link to a search query for the change ID, but if
        there's only one change returned by the query then Gerrit redirects to
        that change, and this query will always return one or zero changes
        because it uses a full unique change ID.
        """
        return f"https://{self.host}/q/{self.id}"

    @property
    def last_seen_status(self) -> str:
        """The status most recently returned by self.get_details().

        May be out of date with the Gerrit backend.
        """
        return self._last_seen_status

    @property
    def revision(self) -> str:
        """The commit hash most recently returned by self.get_details().

        May be out of date with the Gerrit backend.
        """
        return self._revision

    @property
    def success(self) -> bool:
        """Whether the roll was successful.

        A roll is considered successful if CQ passed, or if CQ was
        bypassed and (for a non-dry run) the change was force-submitted.
        """
        return self.presubmit_result in (
            PresubmitResult.SUCCESS,
            PresubmitResult.SKIPPED,
            PresubmitResult.LEFT_FOR_MANUAL_REVIEW,
        )

    @property
    def retrigger_link(self) -> str:
        """Link to retrigger the roll."""
        trigger = (
            f"{self._api.buildbucket.build.builder.project}/"
            f"{self._api.buildbucket.build.builder.builder}"
        )

        for tag in self._api.buildbucket.build.tags:
            if tag.key == "scheduler_job_id":
                trigger = tag.value
                break

        return f"https://luci-scheduler.appspot.com/jobs/{trigger}"

    def raise_if_failed(self) -> None:
        """Raise an informative StepFailure if CQ failed."""
        if self.success:
            return

        assert self.presubmit_result is not None
        summary = [
            f"Failed to roll changes: {FAILURE_REASONS[self.presubmit_result]}.",
            f"\n[{GERRIT_LINK_NAME}]({self.url})",
            f"\n[Retrigger]({self.retrigger_link})",
        ]

        raise recipe_api.StepFailure("\n".join(summary))

    def get_details(
        self, step_name: str, max_attempts: int = 3, **kwargs: Any
    ) -> ChangeDetails:
        """Queries the change-details endpoint for this change.

        Returns:
            A dict corresponding to the Gerrit API response.
        """
        step = self._api.gerrit.change_details(
            step_name,
            str(self.id),
            host=self.host,
            query_params=[
                "CURRENT_REVISION",
                # Include account emails so we can filter for changes from the
                # CV service account.
                "DETAILED_ACCOUNTS",
                # Include whether the change is submittable. If we're no longer
                # waiting on labels and the change is not submittable we'll fail
                # the roll.
                "SUBMITTABLE",
            ],
            max_attempts=max_attempts,
            **kwargs,
        )
        details = step.json.output
        self._last_seen_status = details["status"]
        self._revision = details["current_revision"]

        # Set the number and patchset lazily; they're not required by the
        # constructor, because they can only be determined by querying the
        # Gerrit API, and we want to be able to construct `GerritChange` objects
        # without doing a Gerrit API request since it may take some time for a
        # change to be visible via the API due to backend race conditions.
        if not self.number:
            self.number = details["_number"]
        if not self.patchset:
            self.patchset = details["current_revision_number"]

        return details


class AutoRollerApi(recipe_api.RecipeApi):
    """API for writing auto-roller recipes."""

    m: DEPS
    test_api: TEST_API

    Options = Options

    PresubmitResult = PresubmitResult
    GerritChange = GerritChange

    # Default per-attempt timeout and retry count for `git push` in `_push()`.
    DEFAULT_PUSH_TIMEOUT = datetime.timedelta(minutes=3)
    PUSH_MAX_ATTEMPTS = 5

    # Per-edit budget inside `_create_gerrit_changes()` covering each edit
    # callable, local git staging/commit, and Gerrit duplicate-change lookup.
    PER_EDIT_TIMEOUT = datetime.timedelta(minutes=15)

    # Budget for each individual CQ poll check inside `_wait_for_cq()` so a
    # hung Gerrit/Buildbucket/ResultDB RPC cannot block for the full build
    # `execution_timeout`.
    POLL_CHECK_TIMEOUT = datetime.timedelta(minutes=15)

    # Maximum time to wait for CQ/CV to pick up a plain CQ roll CL (evidenced
    # by any CQ Buildbucket tryjob or a CV start message on the current
    # patchset) before failing fast instead of polling for the full build
    # `execution_timeout`.
    CQ_START_TIMEOUT = datetime.timedelta(minutes=30)

    # Budget for each non-waiting Gerrit/Buildbucket phase outside edits and
    # push (triggering tryjobs, force-submitting, summarizing builds/CCing on
    # failure, and abandoning/submitting in cleanup).
    POST_PRESUBMIT_TIMEOUT = datetime.timedelta(minutes=15)

    def attempt_roll(
        self,
        opts: Options,
        repo_dir: config_types.Path,
        commit_message: str | None = None,
        author_override: git_api.Author | None = None,
        edits: Sequence[EditFunc] = (),
        raise_on_failure: bool = True,
        wait_for_presubmit: bool = True,
    ) -> GerritChange | None:
        """Commit and attempt to submit local edits to a git repo.

        The caller need not run `git add`; any modified files will be
        automatically staged and committed. Untracked files will be ignored
        unless `opts.commit_untracked` is set. Any staged files will also be
        included in the commit.

        The high-level steps it performs are as follows (some of these steps
        will differ slightly in practice depending on argument values, but
        this is what most rollers do):

        1.  Calculate a Gerrit change ID using the local change diff, along
            with several other fields, as the input to a hash function.
        2.  Query Gerrit to see if there's an existing change with the same
            change ID (and thus the same diff).
            -   If there is no duplicate change, commit the local changes and
                push them to Gerrit to create a new change, setting the
                appropriate labels (CQ+1 in dry-run mode, or CQ+2 and CR+2 in
                production mode) using Gerrit push options to avoid making
                separate API request to set the labels.
            -   If there is a change with the same diff:
                -   If we're running in production mode (or in dry-run mode
                    with `rerun_cq_on_dry_run` set), the change probably failed
                    a previous CQ attempt and got abandoned. Restore the change
                    if it's abandoned and then set the Commit-Queue label using
                    the Gerrit CLI.
                -   If we're running in dry-run mode without
                    `rerun_cq_on_dry_run`, assume that we've already done a dry
                    run on the CL, and exit the build early. If the previous
                    dry run succeeded, the build will turn green, otherwise it
                    will turn red. This is to avoid needlessly running CQ many
                    times on a broken dry run CL.
        3. Wait for CQ to complete.
            -   If CQ passes:
                -   If we're running in production mode, then CQ will have
                    submitted the CL after CQ passed. Exit and turn the build
                    green.
                -   If we're running in dry-run mode, abandon the CL now that
                    we're done with it. Then exit and turn the build green.
            -   If CQ fails, abandon the CL and exit, turning the build red.
            -   If the change is manually abandoned while CQ is running, exit
                and turn the build red.

        Args:
            opts (Options): Configuration proto; see options.proto for
                schema.
            repo_dir (Path): The path to the directory containing a local
                copy of the git repo with unstaged changes that will be
                committed and rolled.
            commit_message (str): The commit message for the roll. Note that
                this method will automatically append a Gerrit Change ID and
                several other footers to the change. Also, it may be a
                multiline string (embedded newlines are allowed).
            author_override (dict): Dict representation of a git.Commit_User
                containing name and email keys. If specified, override the
                author of the commit.
            edits (seq of EditFunc): List of functions that make changes to the
                repository and should each generate a separate commit to roll,
                returning the desired commit message and author override. This
                is useful when it's desired to roll multiple commits as separate
                roll changes instead of squashed into one roll change. Only
                supported for force_submit rollers. Each edit (along with its
                staging, duplicate lookup, and commit steps) runs under
                `PER_EDIT_TIMEOUT`.
            raise_on_failure (bool): Whether to raise an exception if the
                roll fails.
            wait_for_presubmit (bool): Whether to wait for presubmit to complete.

        Returns:
            A GerritChange corresponding to the roll CL created, or None if
            there were no changes to roll.
        """
        opts = self._opts_with_defaults(opts)

        if edits:
            assert not author_override, "author_override cannot be set with edits"
            assert not commit_message, "commit_message cannot be set with edits"
            # Things get complicated if we need to monitor CQ for a whole stack
            # of changes, so only allow edits for force-submit rolls for now.
            assert len(edits) == 1 or opts.force_submit, (
                "multiple edits are only supported for force-submit rolls"
            )
        else:
            assert commit_message, "commit_message is required if edits is unspecified"
            # Default is a no-op edit, assumes that the caller has already made
            # the desired changes.
            edits = [lambda: (commit_message, author_override)]

        # Create the change both locally and remotely and push, applying the
        # specified labels (which will trigger CQ if the Commit-Queue label is
        # set). `_create_gerrit_changes()` bounds each edit with
        # `PER_EDIT_TIMEOUT` and the push phase with `_push_phase_timeout()`.
        changes = self._create_gerrit_changes(opts, repo_dir=repo_dir, edits=edits)
        if not changes:
            self.m.step.empty("no changes to roll")
            return None

        # TODO: If we ever have a roller that calls attempt_roll multiple
        # times, change the logic below to append to gerrit_changes instead
        # of overwriting it.
        with self.m.step.nest("output gerrit change id") as pres:
            pres.properties["gerrit_changes"] = []
            for change in changes:
                entry = {
                    "host": change.host,
                    "change_id": str(change.id),
                    "dry_run": opts.dry_run,
                }
                pres.properties["gerrit_changes"].append(entry)

        # If not setting Commit-Queue on upload we shouldn't try to clear it
        # in _ensure_abandoned(). By default we set Commit-Queue, so if it's
        # not explicitly mentioned assume we're setting it.
        clear_commit_queue = bool(opts.labels_to_set.get("Commit-Queue", True))

        if opts.force_submit:
            with self.m.time.timeout(self.POST_PRESUBMIT_TIMEOUT):
                for change in changes:
                    change.presubmit_result = PresubmitResult.SKIPPED
                    if opts.dry_run:
                        self._ensure_abandoned(
                            change,
                            reason="would force-submit",
                            notify_option=opts.cl_notify_option,
                            clear_commit_queue=clear_commit_queue,
                        )
                # Submitting the top change of the stack should cause the rest
                # to be submitted as well.
                if not opts.dry_run:
                    self._force_submit(changes[-1])
            return changes[-1]

        assert len(changes) == 1, (
            "unexpectedly got multiple changes in non-force-submit mode"
        )
        change = changes.pop()

        # If uploading the CL for manual review or wait_for_presubmit is set
        # to False, don't wait for CQ, and don't try to submit/abandon.
        if opts.reviewer_emails or not wait_for_presubmit:
            change.presubmit_result = PresubmitResult.LEFT_FOR_MANUAL_REVIEW
            return change

        # Skip nonblocking tryjobs when reusing an existing identical CL
        # (e.g. restored from a previous roll attempt) to avoid
        # re-triggering duplicate builds for the same diff.
        if (
            opts.nonblocking_tryjobs
            and not opts.dry_run
            and not opts.no_tryjobs
            and not change.is_reused
        ):
            try:
                # Scope the timeout to nonblocking tryjob triggering alone so a
                # timeout here does not poison the deadline for blocking
                # tryjobs below.
                with self.m.time.timeout(self.POST_PRESUBMIT_TIMEOUT):
                    if not change.number or not change.patchset:
                        change.get_details("get change details", max_attempts=5)
                    self._trigger_tryjobs(
                        change,
                        opts.nonblocking_tryjobs,
                        step_name="trigger nonblocking tryjobs",
                        include_sub_invs=False,
                        can_outlive_parent=True,
                    )
            except self.m.step.StepFailure as exc:
                step = self.m.step.empty(
                    "failed to trigger nonblocking tryjobs",
                    status=self.m.step.WARNING,
                    raise_on_failure=False,
                )
                step.presentation.step_summary_text = str(exc)

        if opts.include_tryjobs and self._cq_disabled(opts):
            with self.m.time.timeout(self.POST_PRESUBMIT_TIMEOUT):
                if not change.number or not change.patchset:
                    change.get_details("get change details")
                build_ids = self._trigger_tryjobs(
                    change,
                    opts.include_tryjobs,
                    include_sub_invs=opts.include_sub_invs,
                )
            try:
                self._collect_tryjobs(
                    change,
                    build_ids,
                    timeout=int(self._secs_remaining_in_build()),
                )
                change.presubmit_result = PresubmitResult.SUCCESS
            except self.m.step.StepFailure:
                change.presubmit_result = PresubmitResult.FAILURE
        # If we already have a CQ result for this change (e.g. because we found
        # a previous dry run attempt) then don't bother rerunning CQ.
        elif (
            not change.presubmit_result
            or change.presubmit_result == PresubmitResult.MISSING_CQ_COMMENT
        ):
            change.presubmit_result = self._wait_for_cq(change, opts)

        try:
            with self.m.time.timeout(self.POST_PRESUBMIT_TIMEOUT):
                if not change.success or opts.include_sub_invs:
                    with self.m.step.nest("builds") as pres:
                        change.tryjob_status = self._summarize_builds(
                            change=change, opts=opts
                        )
                        change.tryjob_status.present(
                            show_failures_as_step_failures=not change.success,
                            pres=pres,
                        )

                if not change.success and opts.cc_on_failure_emails:
                    self.m.gerrit.set_review(
                        "cc",
                        str(change.id),
                        ccs=opts.cc_on_failure_emails,
                        host=change.host,
                    )
        finally:
            # Give cleanup/submission its own timeout budget so it still runs
            # even if summarizing builds or CCing timed out above.
            with self.m.time.timeout(self.POST_PRESUBMIT_TIMEOUT):
                # Interpret the result and finish.
                if opts.dry_run:
                    # Only abandon the roll on success if it was a dry-run.
                    self._ensure_abandoned(
                        change,
                        reason=f"dry run {'passed' if change.success else 'failed'}",
                        notify_option=opts.cl_notify_option,
                        clear_commit_queue=clear_commit_queue,
                    )
                elif not change.success:
                    self._ensure_abandoned(
                        change,
                        notify_option=opts.cl_notify_option,
                        clear_commit_queue=clear_commit_queue,
                        retrigger_link=True,
                    )
                elif change.last_seen_status and change.last_seen_status != "MERGED":
                    # For Gerrit hosts that do not use CQ, the roller itself
                    # must handle submission.
                    self._force_submit(change)

        if raise_on_failure:
            change.raise_if_failed()

        return change

    def raw_result(
        self, change: GerritChange | None = None, success_text: str | None = None
    ) -> result.RawResult:
        """Return a RawResult object containing a Gerrit link.

        If the change failed, will raise a user-friendly exception with a link
        to the roll CL.

        This is meant to be returned from RunSteps(). If done so, it results in
        the Gerrit link being included in the run summary at the top of the
        build page in MILO and in the "Summary" column of the builder page.

        If `change` is None, we assume that no roll was attempted because
        everything was already up to date.

        Args:
            change (GerritChange or None): The change created for the roll
                attempt, or None if no change was necessary.
            success_text (str): Custom text to include in the summary along
                with the Gerrit link in case of a successful roll, rather
                than the default text.
        """
        if not change:
            return self.nothing_to_roll()

        # Possibly redundant, but doesn't hurt anything.
        change.raise_if_failed()

        if not success_text:
            success_text = f"{'Dry run' if change.dry_run else 'Roll'} succeeded"

        return result.RawResult(
            summary_markdown=f"{success_text}. [{GERRIT_LINK_NAME}]({change.url})",
            status=common_pb.SUCCESS,
        )

    def nothing_to_roll(self) -> result.RawResult:
        """Returns a RawResult suitable for returning from RunSteps.

        Roller recipes should return this value when exiting early due to all
        dependencies already being up to date.
        """
        return result.RawResult(
            summary_markdown="Nothing to roll.",
            status=common_pb.SUCCESS,
        )

    def _opts_with_defaults(self, original_opts: Options) -> Options:
        # Make a copy of `opts` so we can modify it without affecting the
        # caller.
        opts = Options()
        opts.CopyFrom(original_opts)

        assert not (opts.force_submit and opts.no_tryjobs), (
            "`force_submit` and `no_tryjobs` are mutually exclusive"
        )

        assert not (opts.force_submit and opts.include_tryjobs), (
            "`force_submit` and `include_tryjobs` are mutually exclusive"
        )

        assert not (opts.force_submit and opts.nonblocking_tryjobs), (
            "`force_submit` and `nonblocking_tryjobs` are mutually exclusive"
        )

        # Apply defaults.
        opts.upstream_ref = opts.upstream_ref or DEFAULT_UPSTREAM_REF
        opts.poll_interval_secs = opts.poll_interval_secs or 5 * 60

        # The main reason *not* to create unique change IDs is to be able to
        # detect and restore previous identical roll CLs in order to reuse their
        # passed tryjobs. However, force-submitted CLs don't run any tryjobs, so
        # there's little point in trying to reuse old identical CLs, and very
        # unlikely for old identical CLs to exist anyway since it's out of the
        # ordinary for a force-submit roll to fail after uploading a CL but
        # before submitting.
        if opts.force_submit:
            opts.create_unique_change_id = True

        # Shadowed builds are builds manually launched by led and may be run
        # with unreviewed recipe changes. Since roller service accounts have
        # elevated permissions, shadow builds of rollers often use different
        # service accounts without those elevated permissions, so we shouldn't
        # attempt to submit. Since these are manually launched, they can still
        # be manually submitted with CR+2/CQ+2 shortly after launching.
        # Rolls created by dev or try builders should be only used for testing
        # and thus should not get submitted.
        if self.m.buildbucket_util.is_shadowed or self.m.buildbucket_util.is_dev_or_try:
            opts.dry_run = True
            # Retrying a roller tryjob should actually rerun presubmits on the
            # roll CL so it can recover from flakes, rather than caching
            # previous dry-run failures.
            opts.rerun_cq_on_dry_run = True
        return opts

    def _repo_has_uncommitted_files(
        self, repo_dir: config_types.Path, check_untracked: bool
    ) -> bool:
        """Checks whether the git repository at repo_dir has any changes.

        Args:
          repo_dir (Path): Path to the git repository.
          check_untracked (bool): Whether to include untracked files in the check.

        Returns:
          True if there are, and False if not.
        """
        with self.m.context(cwd=repo_dir):
            unstaged_result = self.m.git.ls_files(
                step_name="check for no-op commit: unstaged / ignored files",
                modified=True,
                deleted=True,
                exclude_standard=True,
                others=check_untracked,
            )
            unstaged_result.presentation.logs["stdout"] = (
                unstaged_result.stdout.splitlines()
            )

            # The caller of `attempt_roll` need not stage files since modified
            # files will be automatically added, but any files they stage will
            # be included in the commit, so it's important to check for them.
            # For simplicity, generally the caller should not stage files, but
            # in some cases (e.g. when using `git rm` to delete a submodule)
            # it's difficult to make a change without staging it.

            staged_result = self.m.git.diff(
                step_name="check for no-op commit: staged files",
                cached=True,
                name_only=True,
                step_test_data=lambda: cast(
                    recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
                ).stream_output_text("staged-foo.txt\n" + "staged-bar.txt\n"),
            )
            staged_result.presentation.logs["stdout"] = (
                staged_result.stdout.splitlines()
            )

        return bool(unstaged_result.stdout.strip()) or bool(
            staged_result.stdout.strip()
        )

    def _create_gerrit_changes(
        self,
        opts: Options,
        repo_dir: config_types.Path,
        edits: Sequence[EditFunc],
    ) -> list[GerritChange]:
        """Creates a Gerrit change containing modified files under repo_dir.

        Returns:
            GerritChanges corresponding to the created CLs.
        """
        change_ids = []
        with self.m.context(cwd=repo_dir, infra_steps=True):
            for do_edit in edits:
                with self.m.time.timeout(self.PER_EDIT_TIMEOUT):
                    with self.m.context(infra_steps=False):
                        commit_message, author_override = do_edit()
                        assert commit_message, (
                            "edit function didn't return a commit message"
                        )

                    # Check to see if there are actually any changes in repo_dir
                    # before continuing.
                    if not self._repo_has_uncommitted_files(
                        repo_dir, opts.commit_untracked
                    ):
                        continue

                    self.m.git.add(
                        add_all=opts.commit_untracked,
                        only_tracked=not opts.commit_untracked,
                    )

                    change_id, dupe_details = self._find_usable_change_id(opts)

                    if dupe_details and opts.dry_run:
                        assert len(edits) == 1, (
                            "found dupe but have multiple edits to apply"
                        )
                        if not opts.rerun_cq_on_dry_run:
                            # If we've already done a CQ dry run with these
                            # changes, it's likely a waste of resources to do
                            # additional dry runs.
                            self.m.step.empty("no new changes to dry-run")
                            change = GerritChange(
                                _api=self.m,
                                remote=opts.remote,
                                upstream_ref=opts.upstream_ref,
                                id=change_id,
                                dry_run=opts.dry_run,
                                presubmit_result=self._cq_dry_run_result(dupe_details),
                                is_reused=True,
                                number=dupe_details["_number"],
                                patchset=dupe_details["current_revision_number"],
                            )
                            change._last_seen_status = dupe_details["status"]
                            return [change]

                    if len(commit_message.splitlines()) == 1:
                        # Make sure we have a blank line after the commit
                        # message title.
                        commit_message += "\n"
                    commit_message += "".join(
                        "\n" + footer
                        for footer in self._commit_message_footers(opts, change_id)
                    )

                    self.m.git.commit(
                        message=commit_message,
                        author_override=author_override,
                        all_tracked=True,
                        # Skip hooks because we've already added a Change-Id
                        # footer.
                        no_verify=True,
                    )
                    change_ids.append((change_id, bool(dupe_details)))

            # None of the edits had any effect.
            if not change_ids:
                return []

            with self.m.time.timeout(self._push_phase_timeout(opts)):
                push_step, upstream_ref = self._push(opts)
            # Update the branch in case the push got redirected.
            for change_id, _ in change_ids:
                change_id.branch = upstream_ref

            changes = [
                GerritChange(
                    _api=self.m,
                    remote=opts.remote,
                    upstream_ref=upstream_ref,
                    id=change_id,
                    dry_run=opts.dry_run,
                    is_reused=is_reused,
                )
                for change_id, is_reused in change_ids
            ]
            # Only necessary to link the top change of the stack. Any other
            # changes in the stack will be shown in the relation chain side
            # panel in Gerrit.
            push_step.presentation.links[GERRIT_LINK_NAME] = changes[-1].url
            return changes

    def _commit_message_footers(self, opts: Options, change_id: _ChangeId) -> list[str]:
        footers = [
            f"Roller-URL: {self.m.buildbucket.build_url()}",
        ]
        if opts.roller_owners:
            # Purely for informational purposes; it's useful for build
            # gardeners to have an easily identifiable point of contact for
            # rollers when debugging a breakage caused by a roll.
            footers.append(f"Roller-Owners: {', '.join(opts.roller_owners)}")
        if opts.add_gitwatcher_ignore:
            footers.append("GitWatcher: ignore")
        if opts.labels_to_set.get("Commit-Queue", 1) != 0:
            # `labels_to_set` will contain {"Commit-Queue": 0} if not using
            # CQ.
            #
            # Don't cancel tryjobs after the CL is abandoned, so that all
            # tryjob statuses can be viewed rather than just the first
            # failure.
            footers.append("CQ-Do-Not-Cancel-Tryjobs: true")
        if opts.no_tryjobs:
            footers.append("No-Try: true")
        if opts.include_tryjobs:
            footers.append(
                "Cq-Include-Trybots: "
                + ";".join(
                    [
                        f"{bucket}:{','.join(str(b) for b in builders)}"
                        for bucket, builders in opts.include_tryjobs.items()
                    ]
                )
            )
        if opts.include_commit_footers:
            footers.extend(opts.include_commit_footers)
        footers.append(
            # Convert from a full change ID back to a partial change ID.
            f"Change-Id: {change_id.id}",
        )
        return footers

    def _find_usable_change_id(
        self, opts: Options
    ) -> tuple[_ChangeId, ChangeDetails | None]:
        """Finds a Change-Id for the CL that Gerrit will allow.

        The Change-Id must *NOT* be the same as the Change-Id of an existing
        already-merged CL.

        Given that restriction, we try to make it as likely as possible that
        we'll find and re-CQ+2 an unmerged change with the same diff, if one
        exists.

        Returns:
            The calculated Change-Id, along with the change details of an
            identical change (or None if there is no identical change).
        """
        gerrit_host = self.m.gerrit.host_from_remote_url(opts.remote)
        gerrit_project = self.m.gerrit.project_from_remote_url(opts.remote)

        possible_extra_hash_inputs = [
            # If there's an already-merged CL with the same diff, we'll fall
            # back to including the base revision in the Change-Id hash inputs.
            # Barring a race condition with an identical roller, it should be
            # impossible for this CL to have the same diff *and* the same base
            # revision as an already-merged CL.
            self.m.git.rev_parse("HEAD"),
            # If all else fails, we'll give up on trying to find and restore an
            # identical change and just try to get a unique Change Id.
            str(self.m.random.random()),
        ]
        for i in range(len(possible_extra_hash_inputs) + 1):
            with self.m.step.nest("calculate Change-Id") as presentation:
                partial_change_id = self._calculate_change_id(
                    opts.create_unique_change_id,
                    extra_hash_inputs=possible_extra_hash_inputs[:i],
                )
                presentation.step_text = partial_change_id
                change_id = self._full_change_id(
                    gerrit_project, opts.upstream_ref, partial_change_id
                )
                # No point in doing a search for identical rolls, we already
                # know this change ID is unique.
                if opts.create_unique_change_id:
                    return change_id, None

            # Check to see if there's an existing identical roll CL that the roller
            # abandoned (probably because it failed in CQ).
            change_query_step = self.m.gerrit.change_query(
                "check for identical roll",
                f"change:{change_id}",
                query_params=[
                    "MESSAGES",
                    # Include account emails so we can filter for changes from
                    # the CV service account.
                    "DETAILED_ACCOUNTS",
                ],
                host=gerrit_host,
                test_data=cast(
                    recipe_test_api.RecipeTestApi, self.m.json.test_api
                ).output([]),
            )
            identical_changes = change_query_step.json.output
            if not identical_changes:
                return change_id, None

            def _change_url(details: ChangeDetails) -> str:
                return f"https://{gerrit_host}/{details['_number']}"

            for c in identical_changes:
                link_name = f"CL {int(c['_number'])} ({c['status'].lower()})"
                change_query_step.presentation.links[link_name] = _change_url(c)

            # There's something weird going on if there's more than one
            # identical change (Gerrit is supposed to make this
            # impossible) so we should just exit.
            assert len(identical_changes) == 1, f"{len(identical_changes)} != 1"
            change_details = identical_changes[0]

            if change_details["status"] == "MERGED":
                # If there's a merged change with the same change ID, we'll
                # recalculate the change ID using more specific hash inputs.
                continue
            elif change_details["status"] == "ABANDONED" and (
                not opts.dry_run or opts.rerun_cq_on_dry_run
            ):
                # Don't bother restoring abandoned changes in dry-run mode
                # unless rerunning CQ on dry runs, since otherwise we'll just
                # reuse the result of the previous dry run instead of retrying
                # CQ.
                restore_step = self.m.gerrit.restore_change(
                    "restore CL from previous roll attempt",
                    str(change_id),
                    host=gerrit_host,
                    message="Retrying presubmits.",
                )
                restore_step.presentation.step_text = (
                    "\nfound an identical roll CL that was abandoned."
                )
            else:
                # Either we're in dry-run mode (without rerun_cq_on_dry_run), or
                # the previous roll attempt's CL is open, rather than abandoned.
                # If the change is open, it's likely that either:
                # - Someone restored a previously abandoned auto-roll CL
                #   expecting the roller to pick it back up.
                # - OR the roller failed to clean up properly on its last
                #   attempt.
                # In either case we should re-CQ the CL.
                self.m.step.empty("reusing CL from previous roll attempt")

            return change_id, change_details

        raise self.m.step.InfraFailure(
            "failed to calculate a unique Change-Id for this CL"
        )  # pragma: no cover

    def _calculate_change_id(
        self,
        create_unique_id: bool,
        extra_hash_inputs: Sequence[str] = (),
    ) -> str:
        """Compute a Gerrit change ID for the roll commit.

        This function assumes that it's run in the directory corresponding to
        the git repo that will contain the roll commit.

        We generate our own change ID because:
        - We need to know the change ID post-push in order to perform operations
          on the change via the Gerrit API. Since we generate the change ID
          ourselves, there's no need to scan Gerrit's `git push` output for the
          change URL, or to query the Gerrit API for the commit hash (such
          queries often fail due to Gerrit backend replication delays).
        - Deterministically generating a change ID using the git diff lets us
          detect when an identical roll has already been attempted, because
          we'll calculate the same change ID as an existing CL.
        """
        mock_diff = textwrap.dedent(
            """\
            diff --git a/foo.txt b/foo.txt
            index 63bcead3a0..b0dff288cd 100644
            --- a/foo.txt
            +++ b/foo.txt
            @@ -16 +16 @@
            -        foo = 5
            +        foo = 6
            diff --git a/bar.txt b/bar.txt
            index 9410318a54..5a8c587f75 100644
            --- a/bar.txt
            +++ b/bar.txt
            @@ -5 +5 @@
            -        bar = 0
            +        bar = 1
            """
        )

        diff_step = self.m.git.diff(
            ref_base="",
            # Include no context around the changed lines to make it less likely
            # that two identical patches will have different diff output
            # depending on whether a recent change touching nearby lines is
            # checked out locally.
            unified=0,
            # Assumes we've already staged the changes we're going to commit.
            cached=True,
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
            ).stream_output_text(mock_diff),
        )

        # git diff output includes a header line for each modified file of the
        # form: "index <oldhash>..<newhash> <mode>". These hashes might vary
        # depending on how much history we have checked out locally, making it
        # less likely that otherwise identical patches will have the same diff
        # output. So strip out these "index" lines in the diff that we use to
        # calculate a Change-Id.
        diff_lines = [
            l for l in diff_step.stdout.split("\n") if not l.startswith("index ")
        ]
        diff_step.presentation.logs["diff (without hashes)"] = diff_lines

        # Use the hash of the diff so that this CL will collide with any older
        # identical CLs. Also include:
        # - The builder name, to ensure that two builders don't try to operate
        #   on the same roll CLs.
        # - Whether this is a led build. If it is a led build it probably means
        #   a developer is trying to test changes to a recipe, so we don't want
        #   CLs created by the led job to collide with CLs created by a
        #   production roller build.
        # - The task service account. If this builder is switched from one
        #   service account to another, we don't want conflicts with a stale
        #   CL that the current task service account can't restore, update, or
        #   abandon.
        tsa = self.m.buildbucket.swarming_task_service_account
        hash_inputs = [
            "\n".join(diff_lines),
            str(self.m.buildbucket.builder_name),
            # TODO(crbug.com/1129577): Use the name of the user who launched the
            # led job instead of a boolean led/no-led so that multiple people
            # can test the same recipe with led without stepping on each other's
            # toes.
            ("led" if self.m.led.launched_by_led else ""),
            tsa if tsa else "",
        ]
        if create_unique_id:
            hash_inputs.append(str(self.m.buildbucket.build.id))
        hash_inputs.extend(extra_hash_inputs)
        hash_step = self.m.git.hash_object(
            # Separate hash inputs with a special string just to be extra
            # unambiguous about which part of the string corresponds to a
            # separate parameter.
            "####".join(hash_inputs),
        )

        return f"I{hash_step.stdout.strip()}"

    def _full_change_id(
        self, project: str, upstream_ref: str, change_id: str
    ) -> _ChangeId:
        """Returns the full (unique) change ID for a change.

        Each Gerrit host only enforces change ID uniqueness per (repo, upstream_ref)
        combination, so a full change ID is required to uniquely identify a change.
        """
        return _ChangeId(project, upstream_ref, change_id)

    def _push_attempt_timeout(self, opts: Options) -> datetime.timedelta:
        # The default push timeout should be relatively low because
        # roller-created commits are quite small. And especially for
        # time-sensitive rollers it's important to not wait ages for a slow `git
        # push` because it may get stuck, in which case we should cancel the
        # attempt and retry.
        if opts.push_timeout_secs:
            return datetime.timedelta(seconds=opts.push_timeout_secs)
        return self.DEFAULT_PUSH_TIMEOUT

    def _push_phase_timeout(self, opts: Options) -> datetime.timedelta:
        # Cover all push retry attempts plus exponential backoff and overhead.
        return self._push_attempt_timeout(
            opts
        ) * self.PUSH_MAX_ATTEMPTS + datetime.timedelta(minutes=5)

    def _push(self, opts: Options) -> tuple[step_data.StepData, str]:
        timeout = self._push_attempt_timeout(opts)

        def do_push() -> tuple[step_data.StepData, str]:
            upload_kwargs = {}
            if opts.remote:
                upload_kwargs["remote"] = self.m.sso.sso_to_https(opts.remote)

            step = self.m.git.upload_cl(
                upstream_ref=opts.upstream_ref,
                labels=self._compute_labels(opts),
                cl_notify_option=cast(
                    git_api.GitApi.Notify | None, opts.cl_notify_option or None
                ),
                cc_emails=opts.cc_emails,
                reviewer_emails=opts.reviewer_emails,
                # Gerrit sometimes rejects pushes with spurious "found private
                # "key" errors, so we disable key checking.
                options=["nokeycheck"] + list(opts.push_options),
                hashtags=list(opts.hashtags),
                timeout=timeout,
                stdout=self.m.raw_io.output_text(),
                stderr=self.m.raw_io.output_text(),
                ok_ret="any",
                **upload_kwargs,
            )
            if step.retcode:
                step.presentation.logs["stderr"] = step.stderr
                # If push fails because the remote change has already been
                # created ("no new changes"), that likely means that a previous
                # failed push attempt actually succeeded on the server side but
                # the success wasn't propagated to the client. So we should
                # consider that to be a success.
                if "(no new changes)" not in step.stderr:
                    step.presentation.status = self.m.step.INFRA_FAILURE
                    self.m.step.raise_on_failure(step)

            match = re.search(
                r"Update redirected to refs/for/refs/heads/([-\w_]+)(%|\.)",
                step.stdout,
            )
            ref = opts.upstream_ref
            if match:
                ref = match.group(1)
                step.presentation.logs["redirect"] = ref
            step.presentation.logs["stdout"] = step.stdout
            return step, ref

        # Retry in case Gerrit backend replication delays cause the backend to
        # think that a recently restored CL is still closed.
        return self.m.utils.retry(
            do_push, max_attempts=self.PUSH_MAX_ATTEMPTS, sleep=5, backoff_factor=2
        )

    def _compute_labels(self, opts: Options) -> dict[str, int]:
        labels = {}
        if not opts.dry_run:
            if opts.bot_commit:
                labels["Bot-Commit"] = 1

        if not opts.force_submit:
            labels["Commit-Queue"] = 1 if opts.dry_run else 2

        if opts.labels_to_set:
            labels.update(opts.labels_to_set)
            labels = {k: v for k, v in labels.items() if v}

        if opts.dry_run:
            if "Bot-Commit" in labels:
                del labels["Bot-Commit"]
            if "Code-Review" in labels:
                del labels["Code-Review"]
        return labels

    def _get_cq_votes(self, details: ChangeDetails) -> set[int]:
        labels = details["labels"] or {}
        cq_label = labels.get("Commit-Queue", {})
        cq_votes = cq_label.get("all", [])
        return {val for vote in cq_votes if (val := vote.get("value"))}

    def _summarize_builds(self, change: GerritChange, opts: Options) -> TryjobStatus:
        predicate = builds_service_pb.BuildPredicate()
        assert change.number and change.patchset, "no change number or patchset"
        predicate.gerrit_changes.append(
            common_pb.GerritChange(
                host=change.host,
                project=change.project,
                change=change.number,
                patchset=change.patchset,
            ),
        )
        predicate.tags.append(
            common_pb.StringPair(key="user_agent", value="cq"),
        )
        predicate.tags.append(
            common_pb.StringPair(key="cq_experimental", value="false"),
        )

        fields = set(self.m.buildbucket.DEFAULT_FIELDS)
        fields.add("summary_markdown")
        if opts.include_sub_invs:
            fields.add("infra.resultdb.invocation")
        search_result = self.m.buildbucket.search(predicate=predicate, fields=fields)

        DictOfBuildLists = Mapping[str, list[build_pb.Build]]
        passed_by_name: DictOfBuildLists = collections.defaultdict(list)
        failed_by_name: DictOfBuildLists = collections.defaultdict(list)
        running_by_name: DictOfBuildLists = collections.defaultdict(list)
        names: set[str] = set()

        now = self.m.time.utcnow()
        invocations = []
        for build in search_result:
            if opts.include_sub_invs and build.infra.resultdb.invocation:
                invocations.append(build.infra.resultdb.invocation)
            if build.HasField("start_time"):
                start_time = build.start_time.ToDatetime()
                if now - start_time > datetime.timedelta(hours=24):
                    continue

            name = "/".join(
                (build.builder.project, build.builder.bucket, build.builder.builder),
            )
            names.add(name)

            if build.status == common_pb.SUCCESS:
                passed_by_name[name].append(build)
            elif build.status in (
                common_pb.FAILURE,
                common_pb.INFRA_FAILURE,
                common_pb.CANCELED,
            ):
                failed_by_name[name].append(build)
            else:
                running_by_name[name].append(build)

        if invocations:
            self.m.resultdb.include_invocations(
                self.m.resultdb.invocation_ids(invocations)
            )

        sorted_names = sorted(names)

        tryjob_status = TryjobStatus(api=self.m)

        for name in sorted_names:
            # If there are any passes for a builder ignore all failures/running builds.
            if name in passed_by_name:
                tryjob_status.passed[name] = passed_by_name[name][0]

            # If there are any running builds ignore all failures.
            elif name in running_by_name:
                tryjob_status.running[name] = running_by_name[name][0]

            elif name in failed_by_name:
                tryjob_status.failed[name] = failed_by_name[name][0]

        return tryjob_status

    def _has_cq_start_message(self, details: ChangeDetails) -> bool:
        """Returns whether CV/CQ has posted a start message on the current patchset."""
        current_rev = details.get("current_revision_number")
        for message in details.get("messages") or []:
            msg_rev = message.get("_revision_number")
            if current_rev and msg_rev and msg_rev != current_rev:
                continue
            author = message.get("real_author") or message.get("author", {})
            if not author.get("email", "").endswith(CQ_SERVICE_ACCOUNT_DOMAIN):
                continue
            if any(msg in message.get("message", "") for msg in START_MESSAGES):
                return True
        return False

    def _is_cq_complete(
        self,
        change: GerritChange,
        opts: Options,
        iteration_pres: engine_types.StepPresentation,
    ) -> _CqPollResult:
        """Polls Gerrit and Buildbucket once to check CQ status.

        Returns:
            A `_CqPollResult` with:
              - `presubmit_result`: Terminal `PresubmitResult`,
                `MISSING_CQ_COMMENT`, or `None` if presubmit is still running.
              - `cq_started`: Whether CQ/CV activity was observed on the
                current patchset (any CQ Buildbucket tryjob or a CV start
                message), or the CL already merged.
        """
        with self.m.context(infra_steps=True):
            details = change.get_details("status")

        # If the CQ label is un-set, then that means either:
        # * CQ failed (production mode), or
        # * CQ finished (dry-run mode).
        #
        # 'recommended' and 'approved' are objects that appear for a label if
        # somebody gave the label a positive vote (maximum vote (+2) for approved,
        # non-maximum (+1) for 'recommended') and contains the information of one
        # reviewer who gave this vote. There are 4 different states for a label in
        # this sense: 'rejected', 'approved', 'disliked', and 'recommended'. For a
        # given label, only one of these will be shown if the label has any votes
        # in priority order 'rejected' > 'approved' > 'disliked' > 'recommended'.
        # Unfortunately, this is the absolute simplest way to check this. Gerrit
        # provides an 'all' field that contains every vote, but iterating over
        # every vote, or operating under the assumption that there's at least one
        # causes more error cases.
        #
        # Read more at:
        # https://gerrit-review.googlesource.com/Documentation/rest-api-changes.html#get-change-detail

        if details["status"] == "ABANDONED":
            return _CqPollResult(PresubmitResult.ABANDONED, cq_started=False)

        # If it merged, we're done! (Even if this is a dry run.)
        if details["status"] == "MERGED":
            return _CqPollResult(PresubmitResult.SUCCESS, cq_started=True)

        success_statuses = {"approved"}
        if opts.permit_recommended:
            success_statuses.add("recommended")
        failure_statuses = set(LABEL_STATUSES) - success_statuses

        # Wait on all extra non-CQ labels before checking CQ.
        for label in opts.labels_to_wait_on:
            with self.m.step.nest(f"check {label} label") as pres:
                if label not in details["labels"]:
                    pres.step_summary_text = "no such label"
                    return _CqPollResult(PresubmitResult.FAILURE, cq_started=False)
                votes = details["labels"].get(label)
                for status in LABEL_STATUSES:
                    if status in votes:
                        with self.m.step.nest("status") as status_pres:
                            status_pres.step_summary_text = status
                if failure_statuses.intersection(votes):
                    pres.step_summary_text = "failed"
                    return _CqPollResult(PresubmitResult.FAILURE, cq_started=False)
                if success_statuses.intersection(votes):
                    pres.step_summary_text = "succeeded"
                else:
                    pres.step_summary_text = "incomplete"
                    return _CqPollResult(None, cq_started=False)

        # Check for the merged status only *after* checking `labels_to_wait_on`
        # so that we exit early if presubmits failed, rather than waiting for
        # the roller to time out.
        if opts.wait_for_merge and details["status"] != "MERGED":
            return _CqPollResult(None, cq_started=False)

        # By now we have passed all the non-CQ labels, so if we're not in a dry run
        # then the change should be submittable. If not, then we're not going to be
        # able to submit. The most likely cases for this would be a drive-by CR-2
        # vote, or an otherwise submittable change in a topic where not all changes
        # are submittable.
        # In case "submittable" doesn't show up when expected, don't exit early.
        if not opts.dry_run and not details.get("submittable", True):
            if opts.wait_for_submittable:
                return _CqPollResult(None, cq_started=False)
            return _CqPollResult(PresubmitResult.FAILURE, cq_started=False)

        set_cq = opts.labels_to_set.get("Commit-Queue")

        # If there's no "Commit-Queue" label or we aren't using CQ for this change
        # don't attempt to wait on CQ to complete. (Presumably there's a non-CQ
        # presubmit system that was handled through labels_to_wait_on above, and if
        # we got here that non-CQ presubmit system has passed.)
        if "Commit-Queue" not in details["labels"] or set_cq == 0:
            return _CqPollResult(PresubmitResult.SUCCESS, cq_started=False)

        tryjob_status = self._summarize_builds(change=change, opts=opts)
        tryjob_status.present(
            show_failures_as_step_failures=False,
            pres=iteration_pres,
        )
        cq_started = bool(
            tryjob_status.passed or tryjob_status.failed or tryjob_status.running
        ) or self._has_cq_start_message(details)

        # If the properties say to set Commit-Queue to 1 regardless of whether
        # this is a dry run then we're likely mixing CQ with other presubmits,
        # and we want to submit after all presubmits run. In this case use the
        # dry run processing even if not in a dry run.
        if opts.dry_run or set_cq == 1:
            dry_run_result = self._cq_dry_run_result(details)
            if dry_run_result:
                return _CqPollResult(dry_run_result, cq_started=cq_started)
        else:
            # If CQ drops the CQ+2 label at any point (i.e. 'approved' state), then
            # that always means CQ has failed. CQ will always remove the CQ+2 label
            # when it fails, and it will never remove it on success.
            #
            # Note: Because CQ won't unset the the CQ+2 label when it merges, there's
            # no chance that we might see that the CL hasn't merged with the CQ+2
            # label unset on a successful CQ.
            if 2 not in self._get_cq_votes(details):
                return _CqPollResult(PresubmitResult.FAILURE, cq_started=cq_started)

        # CQ is still running.
        return _CqPollResult(None, cq_started=cq_started)

    def _cq_dry_run_result(
        self, change_details: ChangeDetails
    ) -> PresubmitResult | None:
        # If CQ drops the CQ+1 label (i.e. 'recommended' state), then that means
        # CQ finished trying. CQ will always remove the CQ+1 label when it's
        # finished, regardless of success or failure.
        if 1 in self._get_cq_votes(change_details):
            return None

        # Unfortunately the only way to determine whether the dry run has passed
        # or failed is to check whether one of CQ's most recent dry run comments has
        # a specific string.
        messages = change_details["messages"] or []
        cq_messages = []
        for message in messages:
            author = message.get("real_author") or message.get("author", {})
            if author.get("email", "").endswith(CQ_SERVICE_ACCOUNT_DOMAIN):
                cq_messages.append(message)
        cq_messages.reverse()
        for message in cq_messages[0:2]:
            for msg in PASSED_DRY_RUN_MESSAGES:
                if msg in message["message"]:
                    return PresubmitResult.SUCCESS
            for msg in FAILED_DRY_RUN_MESSAGES:
                if msg in message["message"]:
                    return PresubmitResult.FAILURE

            # If we see a message that CQ is starting, don't check any more messages
            # because they refer to prior CQ runs.
            for msg in START_MESSAGES:
                if msg in message["message"]:
                    return PresubmitResult.MISSING_CQ_COMMENT

        # If we're here, the CQ label was removed but CQ Bot didn't comment the
        # status yet.
        return PresubmitResult.MISSING_CQ_COMMENT  # pragma: no cover

    def _secs_remaining_in_build(self, current_time: float | None = None) -> float:
        if current_time is None:
            current_time = self.m.time.time()
        elapsed_time = current_time - self.m.buildbucket.build.start_time.seconds
        return self.m.buildbucket.build.execution_timeout.seconds - elapsed_time

    def _wait_for_cq(self, change_id: GerritChange, opts: Options) -> PresubmitResult:
        """Polls gerrit to see if CQ was successful.

        Returns a PresubmitResult representing the status of CQ.
        """
        # Wait 30 seconds before polling for the first time to guard against Gerrit
        # minor replication delays.
        wait_time = 30

        # If waiting on additional labels it's possible they've been set to +1
        # or -1 based on a previous run and reinvoking won't immediately clear
        # them. In that case we need to give the non-CQ presubmits time to clear
        # existing votes when starting jobs.
        if opts.labels_to_wait_on:
            wait_time = 5 * 60

        self.m.time.sleep(wait_time)

        # Only enforce CQ-start stall detection for plain CQ rolls; non-CQ
        # label waits, topic/merge waits, and No-Try rolls may legitimately
        # wait without CQ starting tryjobs.
        check_cq_start = not (
            opts.labels_to_wait_on
            or opts.wait_for_merge
            or opts.wait_for_submittable
            or opts.no_tryjobs
            or self._cq_disabled(opts)
        )
        cq_started = False
        wait_start_time: float | None = None

        with self.m.step.nest("check for completion"):
            # Include one-time tolerance for the indeterminate CQ result where
            # we are waiting for the CQ result comment to be posted.
            wait_for_comment = True
            for i in itertools.count():
                with self.m.step.nest(f"check if done ({i})") as pres:
                    # Bound each poll iteration so a hung Buildbucket or
                    # ResultDB RPC cannot block for the full execution_timeout.
                    with self.m.time.timeout(self.POLL_CHECK_TIMEOUT):
                        poll = self._is_cq_complete(change_id, opts, pres)
                    status = poll.presubmit_result
                    cq_started = cq_started or poll.cq_started
                    if status == PresubmitResult.MISSING_CQ_COMMENT:
                        # Unset the flag so that we no longer tolerate a missing CQ
                        # result comment.
                        if wait_for_comment:
                            wait_for_comment = False
                        else:
                            raise self.m.step.InfraFailure(
                                "CQ removed the CQ+1 vote but didn't post a message with the dry run result"
                            )
                    elif status:
                        return status

                    # If none of the terminal conditions above were reached (that is, there were
                    # no label changes from what we initially set, and the change has not
                    # merged or abandoned), then we should wait for |poll_interval_secs| before
                    # trying again. Don't sleep after the final check.
                    now = self.m.time.time()
                    if wait_start_time is None:
                        wait_start_time = now
                    if (
                        check_cq_start
                        and status is None
                        and not cq_started
                        and now - wait_start_time
                        >= self.CQ_START_TIMEOUT.total_seconds()
                    ):
                        return PresubmitResult.CQ_START_TIMEOUT
                    if (
                        self._secs_remaining_in_build(current_time=now)
                        < opts.poll_interval_secs * 3 // 2
                    ):
                        break
                    self.m.time.sleep(opts.poll_interval_secs)

        return PresubmitResult.TIMEOUT

    def _ensure_abandoned(
        self,
        change: GerritChange,
        reason: str | None = None,
        notify_option: str | None = None,
        clear_commit_queue: bool = True,
        retrigger_link: bool = False,
    ) -> None:
        if not reason:
            assert change.presubmit_result is not None
            reason = FAILURE_REASONS[change.presubmit_result]

        if (
            change.presubmit_result
            in (PresubmitResult.TIMEOUT, PresubmitResult.CQ_START_TIMEOUT)
            and clear_commit_queue
        ):
            # CQ automatically removes the CQ label in case of a tryjob
            # failure, but if CQ has not yet completed then we'll need to
            # remove the label ourselves so that CQ doesn't submit the CL right
            # away if and when it's restored by a subsequent roll attempt.
            self.m.gerrit.set_review(
                "remove Commit-Queue label",
                str(change.id),
                labels={"Commit-Queue": 0},
                host=change.host,
            )

        if change.last_seen_status == "ABANDONED":
            step = self.m.step.empty(reason)
        else:
            # Capitalize the first letter and add a period for stylistic
            # consistency with comments added by CQ and by Gerrit itself.
            message = reason[0].upper() + reason[1:].rstrip(".") + "."
            if retrigger_link:
                message += f" To retry this roll go to {change.retrigger_link}."

            step = self.m.gerrit.abandon(
                "abandon roll",
                str(change.id),
                message=message,
                host=change.host,
                notify=notify_option,
            )
            step.presentation.step_text = reason

        step.presentation.links[GERRIT_LINK_NAME] = change.url

    def _force_submit(self, change: GerritChange) -> None:
        def submit_func() -> None:
            self.m.gerrit.submit(
                "force-submit change", str(change.id), host=change.host
            )

        # Retry submission in case Gerrit backend replication delays cause 404s.
        self.m.utils.retry(submit_func, max_attempts=5)

    def _trigger_tryjobs(
        self,
        change: GerritChange,
        tryjobs: Mapping[str, Sequence[str] | struct_pb2.ListValue],
        *,
        step_name: str = "trigger tryjobs",
        include_sub_invs: bool = False,
        can_outlive_parent: bool | None = None,
    ) -> list[str]:
        builders = []
        default_project = self.m.buildbucket.build.builder.project
        for bucket_key, builder_names in tryjobs.items():
            project = default_project
            bucket = bucket_key
            if bucket_key.startswith("luci."):
                parts = bucket_key.split(".")
                if len(parts) >= 3:
                    project = parts[1]
                    bucket = ".".join(parts[2:])
            for bname in builder_names:
                builders.append(
                    builder_common_pb.BuilderID(
                        project=project,
                        bucket=bucket,
                        builder=str(bname),
                    )
                )

        gerrit_change = None
        if change.number:
            gerrit_change = common_pb.GerritChange(
                host=change.host,
                project=change.project,
                change=change.number,
                patchset=change.patchset,
            )

        return self.m.buildbucket_util.trigger_tryjobs(
            step_name=step_name,
            builders=builders,
            gerrit_change=gerrit_change,
            include_sub_invs=include_sub_invs,
            can_outlive_parent=can_outlive_parent,
        )

    def _collect_tryjobs(
        self,
        change: GerritChange,
        build_ids: list[str],
        timeout: int | None = None,
    ) -> None:
        self.m.buildbucket_util.collect_tryjobs(
            step_name="collect tryjobs",
            build_ids=build_ids,
            gerrit_url=change.url,
            tryjobs_type_name="included tryjob",
            timeout=timeout,
        )

    def _cq_disabled(self, opts: Options) -> bool:
        return opts.labels_to_set.get("Commit-Queue") == 0
