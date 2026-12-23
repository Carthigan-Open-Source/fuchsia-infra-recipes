# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from recipe_engine import recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builder_common as builder_common_pb2,
)
from PB.go.chromium.org.luci.cv.api.config.v2 import config as config_pb
from PB.go.chromium.org.luci.cv.api.v0 import (
    run as run_pb,
    service_runs as service_runs_pb,
    tryjob as tryjob_pb,
)
from PB.recipe_modules.fuchsia.gerrit_auto_submit import options as gas_options

# An hour before the clock the tests seed, so tryjobs are reusable by default.
DEFAULT_TRYJOB_CREATE_TIME = datetime.datetime(2025, 1, 1, 11, 0, 0)


def _step_name_prefix(host: str | None, iteration: int | None) -> str:
    parts = []
    if iteration is not None:
        parts.append(str(iteration))
    if host:
        parts.append(host)
    return "".join(part + "." for part in parts)


class GerritAutoSubmitTestApi(recipe_test_api.RecipeTestApi):
    DEFAULT_UPDATED_DATETIME = datetime.datetime(2024, 1, 1, 13, 14, 15)
    TRYJOB_BUILD_ID = 8900000000000000001
    FORMAT = "%Y-%m-%d %H:%M:%S.%f000"

    def host_config(self, **kwargs: Any) -> gas_options.HostConfig:
        return gas_options.HostConfig(**kwargs)

    def options(
        self,
        *host_configs: gas_options.HostConfig,
        max_attempts: int = 4,
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        if not host_configs:
            host_configs = (self.host_config(),)

        opts = gas_options.Options(
            host_configs=host_configs,
            max_attempts=max_attempts,
            **kwargs,
        )

        return self.m.properties(**{"gerrit_auto_submit_options": opts})

    def cq_success(
        self,
        gerrit_host: str | None = None,
        iteration: int | None = None,
        change_num: int = 3965,
    ) -> recipe_test_api.TestData:
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}cq.{change_num}.set CQ+2",
            self.m.json.output({}),
            retcode=0,
        )

    def cq_failure(
        self,
        gerrit_host: str | None = None,
        iteration: int | None = None,
        change_num: int = 3965,
        output: dict[str, Any] | None = None,
    ) -> recipe_test_api.TestData:
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}cq.{change_num}.set CQ+2",
            self.m.json.output({} if output is None else output),
            retcode=1,
        )

    def tryjob_attempt(
        self,
        build_id: int = TRYJOB_BUILD_ID,
        reuse: bool = True,
    ) -> tryjob_pb.TryjobInvocation.Attempt:
        """Creates a TryjobInvocation.Attempt proto."""
        return tryjob_pb.TryjobInvocation.Attempt(
            result=tryjob_pb.TryjobResult(
                buildbucket=tryjob_pb.TryjobResult.Buildbucket(id=build_id)
            ),
            reuse=reuse,
        )

    def tryjob_invocation(
        self,
        build_id: int = TRYJOB_BUILD_ID,
        critical: bool = True,
        attempts: Sequence[tryjob_pb.TryjobInvocation.Attempt] | None = None,
        disable_reuse: bool = False,
        builder: str | None = None,
    ) -> tryjob_pb.TryjobInvocation:
        """Creates a TryjobInvocation proto."""
        if attempts is None:
            attempts = [self.tryjob_attempt(build_id=build_id)]
        builder_config = (
            config_pb.Verifiers.Tryjob.Builder(
                name=builder or "",
                disable_reuse=disable_reuse,
            )
            if disable_reuse or builder
            else None
        )
        return tryjob_pb.TryjobInvocation(
            critical=critical,
            attempts=attempts,
            builder_config=builder_config,
        )

    def buildbucket_build(
        self,
        build_id: int = TRYJOB_BUILD_ID,
        create_time: datetime.datetime | None = DEFAULT_TRYJOB_CREATE_TIME,
        allowed_reuse_modes: Sequence[str] | None = None,
    ) -> build_pb2.Build:
        """Creates a Buildbucket Build proto."""
        build = build_pb2.Build(id=build_id)
        if create_time is not None:
            build.create_time.FromDatetime(create_time)
        if allowed_reuse_modes is not None:
            build.output.properties.update(
                {
                    "$recipe_engine/cq/output": {
                        "reusability": {"modeAllowlist": list(allowed_reuse_modes)}
                    },
                }
            )
        return build

    def quota_notice_message(self, patchset=1):
        """Creates the message CV posts when a run waits on the user's quota."""
        return {
            "id": f"msg_quota_{patchset}",
            "author": {"_account_id": 62965, "name": "CQ Bot"},
            "message": (
                f"Patch Set {patchset}:\n\nUser user@google.com has exhausted "
                "their run quota. This run will start once the quota balance "
                "has recovered."
            ),
            "_revision_number": patchset,
            "date": "2025-01-01 11:55:00.000000000",
        }

    def rerun_invocation(
        self,
        builder="linux",
        status=tryjob_pb.TryjobStatus.FAILED,
        build_id=TRYJOB_BUILD_ID,
        triggered=True,
    ):
        """Creates a critical TryjobInvocation for a run that later failed."""
        name = f"project/try/{builder}"
        attempts = []
        if triggered:
            attempts.append(
                tryjob_pb.TryjobInvocation.Attempt(
                    status=status,
                    result=tryjob_pb.TryjobResult(
                        buildbucket=tryjob_pb.TryjobResult.Buildbucket(
                            id=build_id,
                            builder=builder_common_pb2.BuilderID(
                                project="project", bucket="try", builder=builder
                            ),
                        )
                    ),
                )
            )
        return tryjob_pb.TryjobInvocation(
            builder_config=config_pb.Verifiers.Tryjob.Builder(name=name),
            status=status,
            critical=True,
            attempts=attempts,
        )

    def failed_run(
        self,
        invocations,
        patchset=1,
        create_time=datetime.datetime(2025, 1, 1, 10, 0, 0),
        status=run_pb.Run.FAILED,
    ):
        """Creates an ended full CV run for change 3965."""
        run = run_pb.Run(
            status=status,
            mode="FULL_RUN",
            tryjob_invocations=invocations,
        )
        run.cls.append(
            run_pb.GerritChange(
                host="fuchsia-review.googlesource.com",
                change=3965,
                patchset=patchset,
            )
        )
        run.create_time.FromDatetime(create_time)
        return run

    def rerun_search(self, builder="linux", patchset=1, builds=(), error=False):
        """Mocks the Buildbucket search for a passing rerun of `builder`."""
        step_name = f"cq.3965.find passing rerun of {builder} on patchset {patchset}"
        if error:
            return self.step_data(
                step_name,
                self.m.json.output_stream(
                    {"responses": [{"error": {"code": 14, "message": "unavailable"}}]},
                    retcode=1,
                ),
            )
        return self.m.buildbucket.simulated_search_results(
            list(builds), step_name=step_name
        )

    def cv_search_runs_test_data(
        self,
        gerrit_host: str | None = None,
        iteration: int | None = None,
        change_num: int = 3965,
        status: run_pb.Run.Status = run_pb.Run.PENDING,
        has_runs: bool = True,
        verified_run: bool = True,
        tryjob_critical: bool = True,
        tryjob_create_time: datetime.datetime | None = DEFAULT_TRYJOB_CREATE_TIME,
        tryjob_lookup_error: bool = False,
        tryjob_disable_reuse: bool = False,
        runs: Iterable[run_pb.Run] | None = None,
        builds: Sequence[build_pb2.Build] | None = None,
    ) -> recipe_test_api.TestData:
        """Simulates the CV runs for a change, and the tryjobs they reused.

        With `verified_run`, an older SUCCEEDED run backed by one tryjob follows
        the run of `status`. A None `tryjob_create_time` leaves the build
        undated.
        """
        prefix = _step_name_prefix(gerrit_host, iteration)
        if runs is None:
            runs_list = []
            if has_runs:
                runs_list.append(run_pb.Run(status=status, mode="FULL_RUN"))
                if verified_run:
                    runs_list.append(
                        run_pb.Run(
                            status=run_pb.Run.SUCCEEDED,
                            tryjob_invocations=[
                                self.tryjob_invocation(
                                    build_id=self.TRYJOB_BUILD_ID,
                                    critical=tryjob_critical,
                                    disable_reuse=tryjob_disable_reuse,
                                )
                            ],
                        )
                    )
            should_mock_buildbucket = (
                has_runs
                and verified_run
                and tryjob_critical
                and not tryjob_disable_reuse
                and status == run_pb.Run.PENDING
            )
        else:
            runs_list = list(runs)
            is_pending = (
                bool(runs_list)
                and runs_list[0].status == run_pb.Run.PENDING
                and runs_list[0].mode == "FULL_RUN"
            )
            succeeded_run = (
                next((r for r in runs_list if r.status == run_pb.Run.SUCCEEDED), None)
                if is_pending
                else None
            )
            has_critical_tryjobs = bool(
                succeeded_run
                and any(
                    inv.critical and inv.attempts
                    for inv in succeeded_run.tryjob_invocations
                )
            )
            should_mock_buildbucket = is_pending and has_critical_tryjobs

        data = self.step_data(
            f"{prefix}cq.{change_num}.check CV run for {change_num}.request page 1",
            stdout=self.m.proto.output(
                service_runs_pb.SearchRunsResponse(runs=runs_list)
            ),
        )
        if should_mock_buildbucket:
            step_name = f"{prefix}cq.{change_num}.get tryjobs for {change_num}"
            if tryjob_lookup_error:
                data += self.step_data(
                    step_name,
                    self.m.json.output_stream(
                        {"responses": [{"error": {"code": 5, "message": "not found"}}]},
                        retcode=1,
                    ),
                )
            elif builds:
                data += self.m.buildbucket.simulated_get_multi(
                    builds, step_name=step_name
                )
            elif builds is None:
                build = self.buildbucket_build(
                    build_id=self.TRYJOB_BUILD_ID,
                    create_time=tryjob_create_time,
                )
                data += self.m.buildbucket.simulated_get_multi(
                    [build], step_name=step_name
                )
        return data

    def cv_search_runs_failure(
        self,
        gerrit_host: str | None = None,
        iteration: int | None = None,
        change_num: int = 3965,
    ) -> recipe_test_api.TestData:
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}cq.{change_num}.check CV run for {change_num}.request page 1",
            retcode=1,
        )

    def changes_query_test_data(
        self,
        gerrit_host: str | None = None,
        iteration: int | None = None,
        change_num: int = 3965,
        revision: str = "27cc4558b5a3d3387dd11ee2df7a117e7e581822",
        presubmit_verified: bool = False,
        presubmit_verified_date: str | None = None,
        undated_presubmit_verified_message: bool = False,
        presubmit_verified_zero_vote: bool = False,
        user_cq: bool = False,
        user_cq_value: int = 2,
        mega_cq: bool = False,
        auto_submit: bool = True,
        auto_submit_label: str = "Fuchsia-Auto-Submit",
        presubmit_verified_label: str = "Presubmit-Verified",
        extra_presubmit_verified_voters: Iterable[Mapping[str, Any]] | None = None,
        cq_setter: Mapping[str, Any] | None = None,
        extra_cq_voters: Iterable[Mapping[str, Any]] | None = None,
        detailed_accounts: bool = True,
        messages: list[dict[str, Any]] | None = None,
        extra_messages: Iterable[dict[str, Any]] | None = None,
        revisions: dict[str, Any] | None = None,
        extra_changes: Iterable[dict[str, Any]] | None = None,
    ) -> recipe_test_api.TestData:
        """Mocks the eligibility query.

        `extra_changes` are raw change dicts returned after the default one.
        """
        labels: dict[str, dict[str, Any]] = {}
        if auto_submit:
            labels[auto_submit_label] = {
                "approved": {"_account_id": 125215, "email": "labeler@google.com"}
            }
        if user_cq:
            # Mirror what Gerrit actually returns for a 0/+1/+2 label: the
            # maximum vote shows up in `approved` and the per-user votes in
            # `all`. There is no top-level `value` key. DETAILED_ACCOUNTS adds
            # `email` to every account reference.
            voter: dict[str, Any] = {"_account_id": 63704, "email": "user@google.com"}
            if cq_setter:
                voter.update(cq_setter)
            votes: list[dict[str, Any]] = [{**voter, "value": user_cq_value}]
            votes.extend({**extra, "value": 2} for extra in extra_cq_voters or [])
            cq_label: dict[str, Any] = {
                "optional": True,
                "all": votes,
                "values": {" 0": "Not ready", "+1": "Dry run", "+2": "Commit"},
            }
            # Gerrit reports only one account for the label even when several
            # accounts voted the maximum value, under `approved` for the
            # maximum value and `recommended` for any lower positive value.
            if user_cq_value == 2:
                cq_label["approved"] = voter
            else:
                cq_label["recommended"] = voter
            labels["Commit-Queue"] = cq_label
        if mega_cq:
            labels["Mega-CQ"] = {
                "approved": {"_account_id": 63704, "email": "user@google.com"}
            }
        if presubmit_verified:
            # No `date` key: the `luci gerrit` CLI unmarshals votes through a
            # struct that has no Date field, so real output never carries one.
            # The date lives on the corresponding message instead.
            vote = {
                "value": 1,
                "_account_id": 999999,
                "email": "presubmit-bot@example.com",
            }
            votes = []
            if presubmit_verified_zero_vote:
                # Gerrit lists accounts that have not actually approved in
                # `all` with a value of 0, and never dates those entries.
                votes.append(
                    {
                        "value": 0,
                        "_account_id": 111111,
                        "email": "reviewer@google.com",
                    }
                )
            votes.append(vote)
            # Gerrit reports one entry per account that voted, so a label can
            # carry several +1s, e.g. when more than one presubmit bot votes.
            votes.extend(
                {**extra, "value": 1} for extra in extra_presubmit_verified_voters or []
            )
            labels[presubmit_verified_label] = {
                "approved": {"_account_id": 999999},
                "all": votes,
            }
        if not detailed_accounts:
            # Without DETAILED_ACCOUNTS, or when the caller may not see them,
            # Gerrit returns bare account ids with no email.
            for label in labels.values():
                for account in (label.get("approved"), *label.get("all", [])):
                    if account:
                        account.pop("email", None)
        if messages is None:
            messages = []
            if presubmit_verified:
                message = {
                    "id": "msg_presubmit_verified",
                    "author": {
                        "_account_id": 999999,
                        "name": "Presubmit-Verified Bot",
                    },
                    "message": f"Patch Set 1: {presubmit_verified_label}+1",
                    "_revision_number": 1,
                }
                if not undated_presubmit_verified_message:
                    message["date"] = (
                        presubmit_verified_date or "2025-01-01 11:30:00.000000000"
                    )
                messages.append(message)
            # Appended last so they are the newest, and therefore the first
            # ones scanned when looking backwards for the label vote.
            messages.extend(extra_messages or [])
        if revisions is None:
            revisions = {
                revision: {
                    "_number": 1,
                    "kind": "REWORK",
                    "commit": {
                        "message": 'Revert "Implementing Feature X"\n\nChange-Id: I8473b95934b5732ac55d26311a706c9c2bde9939\n',
                    },
                }
            }
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}get eligible.get changes",
            self.m.json.output(
                [
                    {
                        "id": "myProject~main~I8473b95934b5732ac55d26311a706c9c2bde9939",
                        "project": "myProject",
                        "branch": "main",
                        "change_id": "I8473b95934b5732ac55d26311a706c9c2bde9939",
                        "subject": 'Revert "Implementing Feature X"',
                        "status": "NEW",
                        "created": "2013-02-01 09:59:32.126000000",
                        "updated": "2013-02-21 11:16:36.775000000",
                        "_number": change_num,
                        "owner": {"name": "John Doe"},
                        "current_revision": revision,
                        "labels": labels,
                        "messages": messages,
                        "revisions": revisions,
                    },
                    *(extra_changes or []),
                ]
            ),
        )

    def changes_submitted_together_test_data(
        self,
        other_change_count: int = 0,
        gerrit_host: str | None = None,
        iteration: int | None = None,
        change_num: int = 3965,
    ) -> recipe_test_api.TestData:
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}get eligible.find dependent changes for {change_num}",
            self.m.json.output(
                {
                    "changes": [
                        {
                            "id": "myProject~main~I8473b95934b5732ac55d26311a706c9c2bde994%d"
                            % n,
                        }
                        for n in range(other_change_count)
                    ],
                    "non_visible_changes": other_change_count,
                }
            ),
        )

    def mergeable_test_data(
        self,
        mergeable: bool = True,
        retcode: int = 0,
        gerrit_host: str | None = None,
        iteration: int | None = None,
        change_num: int = 3965,
    ) -> recipe_test_api.TestData:
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}cq.{change_num}.get mergeable",
            self.m.json.output({"mergeable": mergeable}),
            retcode=retcode,
        )

    def mergeable_failure(
        self,
        gerrit_host: str | None = None,
        iteration: int | None = None,
        change_num: int = 3965,
    ) -> recipe_test_api.TestData:
        return self.step_data(
            f"{_step_name_prefix(gerrit_host, iteration)}cq.{change_num}.get mergeable",
            retcode=2,
        )

    def rebase_test_data(
        self,
        success: bool = True,
        gerrit_host: str | None = None,
        iteration: int | None = None,
        change_num: int = 3965,
        new_revision: str | None = "27cc4558b5a3d3387dd11ee2df7a117e7e589999",
        new_patchset: int | None = None,
    ) -> recipe_test_api.TestData:
        """Mocks the rebase step.

        `new_revision` is the current revision Gerrit reports for the rebased
        change.
        """
        step_name = f"{_step_name_prefix(gerrit_host, iteration)}cq.{change_num}.rebase"
        retcode = 0 if success else 1
        if success and new_revision:
            output: dict[str, Any] = {"current_revision": new_revision}
            if new_patchset is not None:
                output["current_revision_number"] = new_patchset
            return self.step_data(
                step_name,
                self.m.json.output(output),
                retcode=retcode,
            )
        return self.step_data(step_name, retcode=retcode)
