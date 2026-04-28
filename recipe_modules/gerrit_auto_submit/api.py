# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import contextlib
import datetime
import functools
import itertools
from collections.abc import Sequence
from typing import TypedDict

from google.protobuf import json_format

from recipe_engine import recipe_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine import result as result_pb2
from PB.recipe_modules.fuchsia.gerrit_auto_submit import options as options_pb
from PB.recipe_modules.fuchsia.gerrit_auto_submit import state as state_pb

from RECIPE_MODULES.fuchsia.tree_status import api as tree_status_api
from RECIPE_MODULES.fuchsia.utils import pluralize

# Timeout for Gerrit API operations.
GERRIT_TIMEOUT = datetime.timedelta(minutes=2)

DEFAULT_MAX_ATTEMPTS = 4


# The return type of api.gerrit.change.change_details().
class Change(TypedDict):
    _number: int
    id: str
    project: str
    current_revision: str


TreeStatusCache = dict[str, tree_status_api.TreeStatus]


class GerritAutoSubmitApi(recipe_api.RecipeApi):
    """Implements a builder that auto-submits CLs.

    Gerrit project.config permissions required by service accounts that use this
    module's `__call__` method:
      - labelAs-Commit-Queue
      - labelAs-Fuchsia-Auto-Submit (or whatever auto-submit label you use)
      - rebase
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Cache mergeability results in memory instead of in builder state so
        # that trivial rebases get retried on every new auto-submit build in
        # case a previous failure was spurious, e.g. failed due to a Gerrit
        # outage or some other reason besides a merge conflict.
        self._mergeability_cache = {}

    def _get_change_url(self, gerrit_host: str, change: Change) -> str:
        return f"https://{gerrit_host}/c/{change['project']}/+/{change['_number']}"

    def get_eligible_changes(
        self,
        gerrit_host: str,
        auto_submit_label: str,
    ) -> list[Change]:
        raw_query = " ".join(
            [
                "is:submittable",
                "is:open",
                "-is:wip",
                "-(label:Commit-Queue+1 OR label:Commit-Queue+2)",
                # Release-Approval+1 and Release-Approval=ok are not equivalent.
                # We add an extra check to make sure we have all eligible CLs.
                f"(label:{auto_submit_label}+1 OR label:{auto_submit_label}=ok)",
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
            ],
            host=gerrit_host,
            max_attempts=3,
            timeout=GERRIT_TIMEOUT,
            test_data=self.m.json.test_api.output([]),
        ).json.output

        eligible_changes = []
        for change in changes:
            with self.m.step.nest(f"get details for {change['_number']}"):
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
                    self.m.step.empty("found dependent changes, not submitting")
                    continue

                self.m.step.empty("eligible")
                eligible_changes.append(change)
        return eligible_changes

    def _set_commit_queue(
        self, gerrit_host: str, change: Change, auto_submit_label: str
    ) -> bool:
        account_id = change["labels"][auto_submit_label]["approved"]["_account_id"]
        step = self.m.gerrit.set_review(
            name="set CQ+2",
            change_id=self.m.url.unquote(change["id"]),
            labels={"Commit-Queue": 2},
            # Set CQ+2 on behalf of the auto-submit labeler so that CQ quota
            # gets counted against a human and so the auto-submit service
            # account doesn't need any CV ACLs.
            on_behalf_of=account_id,
            host=gerrit_host,
            notify="NONE",
            ok_ret="any",
            timeout=GERRIT_TIMEOUT,
        )
        return step.retcode == 0

    def _unset_auto_submit(
        self, gerrit_host: str, change: Change, auto_submit_label: str, attempts: int
    ) -> bool:
        account_id = change["labels"][auto_submit_label]["approved"]["_account_id"]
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

    def filter_state(self, now: datetime.datetime, host_state: state_pb.HostState):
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

    def can_try_submit(
        self,
        now: int,
        change_state: state_pb.ChangeState,
        tree_status: tree_status_api.TreeStatus | None,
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

        # Check if we attempted to submit too recently, based on an exponential
        # backoff. We'll wait 1 hour before retrying after the first attempt, 2
        # hours after the second attempt, 4 after the third, etc.
        next_action_time = (
            change_state.last_action_time.ToDatetime()
            + datetime.timedelta(hours=2 ** (change_state.submit_attempts - 1))
        )
        if now >= next_action_time:
            self.m.step.empty(
                "not too recent, not too many attempts, can submit",
            )
            return True

        self.m.step.empty("last attempt too recent, do not submit")
        return False

    def attempt_conflict_resolution(
        self,
        revision: str,
        change: Change,
        gerrit_host: str,
        dry_run: bool,
    ) -> bool:
        """Try to resolve trivial merge conflicts, if any.

        Returns True if the change was already mergeable or becomes mergeable
        after conflict resolution, false if it's not mergeable.
        """
        if revision not in self._mergeability_cache:
            self._mergeability_cache[revision] = self._attempt_conflict_resolution_impl(
                change, gerrit_host, dry_run
            )
        return self._mergeability_cache[revision]

    def _attempt_conflict_resolution_impl(
        self, change: Change, gerrit_host: str, dry_run: bool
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
        return rebase_step.retcode == 0

    @functools.cache
    def _tree_name_for_change(
        self, gerrit_host: str, change_id: int, project: str, cq_config_name: str
    ) -> str | None:
        group_name = self.m.change_verifier.match_config(
            gerrit_host,
            change_id,
            project=project,
            config_name=cq_config_name,
        )

        # TODO: b/352739671 - If group_name is None, we're not looking at the
        # right project. In that case, we shouldn't CQ+2. Let another
        # auto-submit builder running in the correct project CQ+2, where it will
        # have access to the correct commit-queue.cfg. That way we don't CQ+2 a
        # change when that change's repo has a closed tree. For now, just CQ+2
        # anyway.

        tree_name = None
        cfg = self.m.luci_config.commit_queue(
            project=project,
            config_name=cq_config_name,
            allow_unknown_fields=True,
        )

        for group in cfg.config_groups:
            # If running recipe tests just assume the first group is a match.
            # This greatly simplifies test configuration.
            if group.name == group_name or self._test_data.enabled:
                tree_name = group.verifiers.tree_status.tree_name
                break

        return tree_name

    def _tree_status(
        self,
        gerrit_host: str,
        change_id: int,
        cache: TreeStatusCache,
        project: str,
        cq_config_name: str,
    ) -> tree_status_api.TreeStatus | None:
        tree_name = self._tree_name_for_change(
            gerrit_host, change_id, project, cq_config_name
        )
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
    ) -> list[Change]:
        submitted_changes = []
        for change in changes:
            with self.m.step.nest(str(change["_number"])) as presentation:
                tree_status = self._tree_status(
                    gerrit_host=gerrit_host,
                    change_id=change["_number"],
                    cache=tree_status_cache,
                    project=project,
                    cq_config_name=cq_config_name,
                )
                current_rev = change["current_revision"]
                change_state = host_state.change_states[current_rev]
                change_state.last_seen_time.FromDatetime(now)

                if change_state.submit_attempts >= max_attempts:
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

                if not self.can_try_submit(now, change_state, tree_status):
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

                if dry_run:
                    self.m.step.empty("dry run, skipping submit")
                elif not self._set_commit_queue(gerrit_host, change, auto_submit_label):
                    # Failed to set CQ+2 for some reason, likely transient.
                    continue  # pragma: no cover

                change_state.submit_attempts += 1
                change_state.last_action_time.FromDatetime(now)
                submitted_changes.append(change)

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
    ) -> list[Change]:
        changes = None
        with self.m.step.nest("get eligible") as presentation:
            changes = self.get_eligible_changes(gerrit_host, auto_submit_label)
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

        submitted_changes = []
        for host_config in host_configs:
            gerrit_host = host_config.gerrit_host or "fuchsia-review.googlesource.com"
            auto_submit_label = host_config.auto_submit_label or "Fuchsia-Auto-Submit"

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
