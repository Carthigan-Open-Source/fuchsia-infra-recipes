# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from google.protobuf import json_format as jsonpb

from recipe_engine import post_process, post_process_inputs, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb,
    builds_service as builds_service_pb,
    common as common_pb,
)
from PB.recipe_modules.fuchsia.auto_roller import options as options_pb2

from RECIPE_MODULES.fuchsia.auto_roller.api import (
    CQ_SERVICE_ACCOUNT_DOMAIN,
    FAILED_DRY_RUN_MESSAGES,
    PASSED_DRY_RUN_MESSAGES,
)

_CQ_NO_VOTE = {"Commit-Queue": {"approved": {}}}
_CQ_DRY_RUN = {
    "Commit-Queue": {
        "recommended": {"email": "roller@fuchsia-service-account.com"},
        "all": [{"value": 1}],
    },
}
_CQ_FULL_RUN = {
    "Commit-Queue": {
        "approved": {"email": "roller@fuchsia-service-account.com"},
        "all": [{"value": 2}],
    },
}


class AutoRollerTestApi(recipe_test_api.RecipeTestApi):
    # The Change-Id calculated from the mock diff for a production (non-led)
    # build without `create_unique_change_id`.
    DEFAULT_CHANGE_ID = "I28135185e8ac8c69d0b894c4be54ddbb0ea69d5c"

    def Options(self, **kwargs: Any) -> options_pb2.Options:
        return jsonpb.ParseDict(kwargs, options_pb2.Options())

    def check_done_step_data(
        self,
        output: dict[str, Any],
        name: str = "check for completion.check if done ({}).status",
        iteration: int = 0,
    ) -> recipe_test_api.TestData:
        output.setdefault("current_revision", "abc123")
        output.setdefault("_number", 123456)
        output.setdefault("current_revision_number", 3)
        name = name.format(iteration)
        return self.step_data(name, self.m.json.output(output))

    def success(self, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        """Returns mock data indicating a successful roll."""
        output = {
            "status": "MERGED",
            "labels": kwargs.pop("labels", _CQ_FULL_RUN),
        }
        return self.check_done_step_data(output, *args, **kwargs)

    def failure(self, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        """Returns mock data indicating a CQ failure."""
        output = {
            "status": "NEW",
            "labels": kwargs.pop("labels", _CQ_NO_VOTE),
            "submittable": kwargs.pop("submittable", True),
        }
        return self.check_done_step_data(output, *args, **kwargs)

    def dry_run_incomplete(self, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        """Returns mock data indicating a dry run is in progress."""
        output = {
            "status": "NEW",
            "labels": kwargs.pop("labels", _CQ_DRY_RUN),
            "messages": [
                {
                    "message": "Dry run: CQ is trying the patch",
                    "real_author": {
                        "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                    },
                },
            ],
            "submittable": kwargs.pop("submittable", False),
        }
        return self.check_done_step_data(output, *args, **kwargs)

    def dry_run_failure(self, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        """Returns mock data indicating a dry run is complete."""
        output = {
            "status": "NEW",
            "labels": kwargs.pop("labels", _CQ_NO_VOTE),
            "messages": [
                {
                    "message": "Dry run: CQ is trying the patch",
                    "real_author": {
                        "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                    },
                },
                {
                    "message": FAILED_DRY_RUN_MESSAGES[0],
                    "real_author": {
                        "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                    },
                },
                {
                    # This is to test that the roller ignores comments that aren't
                    # from CQ.
                    "message": "blah",
                    "real_author": {
                        "email": "foo@google.com",
                    },
                },
            ],
            "submittable": kwargs.pop("submittable", False),
        }
        return self.check_done_step_data(output, *args, **kwargs)

    def dry_run_success(self, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        """Returns mock data indicating a dry run is complete."""
        output = {
            "status": "NEW",
            "labels": kwargs.pop("labels", _CQ_NO_VOTE),
            "messages": [
                {
                    "message": "Dry run: CQ is trying the patch",
                    "real_author": {
                        "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                    },
                },
                {
                    "message": PASSED_DRY_RUN_MESSAGES[0],
                    "real_author": {
                        "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                    },
                },
            ],
            "submittable": kwargs.pop("submittable", False),
        }
        return self.check_done_step_data(output, *args, **kwargs)

    def timeout(self, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        """Returns mock data indicating a roller timeout."""
        output = {
            "status": "NEW",
            "labels": kwargs.pop("labels", _CQ_FULL_RUN),
            "submittable": kwargs.pop("submittable", True),
        }
        if (messages := kwargs.pop("messages", None)) is not None:
            output["messages"] = messages
        return self.check_done_step_data(output, *args, **kwargs)

    def abandoned(self, *args: Any, **kwargs: Any) -> recipe_test_api.TestData:
        """Returns mock data indicating a successful roll."""
        output = {
            "status": "ABANDONED",
            "labels": kwargs.pop("labels", _CQ_FULL_RUN),
        }
        return self.check_done_step_data(output, *args, **kwargs)

    def _build(self, **kwargs: Any) -> build_pb.Build:
        kwargs.setdefault(
            "tags",
            [
                common_pb.StringPair(key="user_agent", value="cq"),
                common_pb.StringPair(key="cq_experimental", value="false"),
            ],
        )
        kwargs.setdefault("start_time", datetime.datetime(1970, 1, 1, 0, 0, 2))
        return self.m.buildbucket.try_build_message(**kwargs)

    def scheduled_build(self, **kwargs: Any) -> build_pb.Build:
        return self._build(status="SCHEDULED", **kwargs)

    def running_build(self, **kwargs: Any) -> build_pb.Build:
        return self._build(status="STARTED", **kwargs)

    def failure_build(self, **kwargs: Any) -> build_pb.Build:
        kwargs.setdefault("summary_markdown", "failed test unit_test_1")
        return self._build(status="FAILURE", **kwargs)

    def infra_failure_build(self, **kwargs: Any) -> build_pb.Build:
        kwargs.setdefault("summary_markdown", "some kind of exception")
        return self._build(status="INFRA_FAILURE", **kwargs)

    def passed_build(self, **kwargs: Any) -> build_pb.Build:
        return self._build(status="SUCCESS", **kwargs)

    def builds(
        self,
        *builds: build_pb.Build,
        name: str = "check for completion.check if done ({}).buildbucket.search",
        iteration: int = 0,
    ) -> recipe_test_api.TestData:
        return self.m.buildbucket.simulated_search_results(
            list(builds),
            step_name=name.format(iteration),
        )

    def trigger_tryjobs(
        self,
        tryjob_msgs: Sequence[build_pb.Build],
        step_name: str = "trigger tryjobs",
    ) -> recipe_test_api.TestData:
        responses = [{"schedule_build": m} for m in tryjob_msgs]
        return self.m.buildbucket.simulated_schedule_output(
            batch_response=builds_service_pb.BatchResponse(responses=responses),
            step_name=f"{step_name}.schedule",
        )

    def collect_tryjobs(
        self, tryjob_msgs: Sequence[build_pb.Build]
    ) -> recipe_test_api.TestData:
        return self.m.buildbucket.simulated_collect_output(
            tryjob_msgs,
            step_name="collect tryjobs.collect",
        )

    def test(  # pyrefly: ignore[bad-override]
        self, name: str, *args: Any, **kwargs: Any
    ) -> recipe_test_api.TestData:
        """Returns a test case with a short timeout and a seeded clock."""
        kwargs.setdefault("execution_timeout", 100)
        return (
            self.m.buildbucket_util.test(name, *args, **kwargs)
            + self.m.time.seed(0)
            + self.m.time.step(1)
        )

    def properties(
        self,
        create_unique_change_id: bool = False,
        dry_run: bool = False,
        commit_untracked: bool = False,
        no_tryjobs: bool = False,
        force_submit: bool = False,
        include_commit_footers: Sequence[str] | None = None,
        include_sub_invs: bool = False,
        include_tryjobs: Mapping[str, Sequence[str]] | None = None,
        nonblocking_tryjobs: Mapping[str, Sequence[str]] | None = None,
        labels_to_set: Mapping[str, int] | None = None,
        labels_to_wait_on: Sequence[str] | None = None,
        bot_commit: bool = False,
        add_gitwatcher_ignore: bool = False,
        reviewer_emails: Sequence[str] | None = None,
        permit_recommended: bool = False,
        wait_for_merge: bool = False,
        push_timeout_secs: int = 0,
        wait_for_submittable: bool = False,
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        """Returns input properties for the auto_roller test recipes."""
        remote = "https://fuchsia.googlesource.com/integration"
        props = {
            "remote": remote,
            "roll_options": self.Options(
                remote=remote,
                bot_commit=bot_commit,
                cc_emails=["noreply@example.com"],
                cc_on_failure_emails=["onfailure@example.com"],
                cl_notify_option="ALL",
                commit_untracked=commit_untracked,
                create_unique_change_id=create_unique_change_id,
                dry_run=dry_run,
                force_submit=force_submit,
                include_commit_footers=include_commit_footers,
                include_sub_invs=include_sub_invs,
                include_tryjobs=include_tryjobs,
                nonblocking_tryjobs=nonblocking_tryjobs,
                labels_to_set=labels_to_set,
                labels_to_wait_on=labels_to_wait_on,
                no_tryjobs=no_tryjobs,
                roller_owners=["foo@example.com", "bar@example.com"],
                add_gitwatcher_ignore=add_gitwatcher_ignore,
                reviewer_emails=reviewer_emails,
                poll_interval_secs=10,
                permit_recommended=permit_recommended,
                wait_for_merge=wait_for_merge,
                push_options=["opt1"],
                push_timeout_secs=push_timeout_secs,
                wait_for_submittable=wait_for_submittable,
            ),
        }
        props.update(kwargs)
        return self.m.properties(**props)

    def previous_dry_run_attempt_data(self, success: bool) -> recipe_test_api.TestData:
        """Mocks an abandoned identical CL that already completed a dry run."""
        message = (
            PASSED_DRY_RUN_MESSAGES[-1] if success else FAILED_DRY_RUN_MESSAGES[-1]
        )
        return self.step_data(
            "check for identical roll",
            self.m.json.output(
                [
                    {
                        "_number": 456,
                        "current_revision_number": 1,
                        "status": "ABANDONED",
                        "labels": None,
                        "messages": [
                            {
                                "message": message,
                                "real_author": {
                                    "email": f"foo@{CQ_SERVICE_ACCOUNT_DOMAIN}",
                                },
                            },
                            {
                                "message": "Abandoned",
                                "tag": "autogenerated:gerrit:abandon",
                            },
                        ],
                    }
                ]
            ),
        )

    def identical_roll_data(self, status: str) -> recipe_test_api.TestData:
        """Mocks a previous roll CL with the same diff and the given status."""
        return self.step_data(
            "check for identical roll",
            self.m.json.output(
                [
                    {
                        "_number": 123,
                        "change_id": "Iabc",
                        "status": status,
                        "current_revision": "abc",
                        "current_revision_number": 1,
                        "revisions": {
                            "abc": {
                                "commit": {"message": "[roll] Previous commit message"}
                            }
                        },
                    }
                ]
            ),
        )

    def push_option(self, pattern: str) -> recipe_test_api.TestData:
        """Asserts that the `git push` refspec options match `pattern`."""
        return self.post_check(
            post_process.StepCommandContains,
            "git push",
            [re.compile(r"%.*" + pattern)],
        )

    def no_push_option(self, pattern: str) -> recipe_test_api.TestData:
        """Asserts that the `git push` refspec options don't match `pattern`."""
        return self.post_check(
            post_process.StepCommandDoesNotContain,
            "git push",
            [re.compile(r"%.*" + pattern)],
        )

    def commit_footer_contains(self, footer: str) -> recipe_test_api.TestData:
        """Asserts that the roll commit message contains `footer`."""
        return self.post_check(
            post_process.StepCommandContains,
            "git commit",
            [re.compile(r"\n" + re.escape(footer) + r"(?:\n|$)")],
        )

    def summary(self, pattern: str) -> recipe_test_api.TestData:
        """Asserts that the build summary (or failure reason) matches."""
        return self.post_process(post_process.SummaryMarkdownRE, pattern)

    def abandoned_because(self, reason: str) -> recipe_test_api.TestData:
        """Asserts that the roll CL was abandoned for `reason`."""
        return self.post_check(post_process.MustRun, "abandon roll") + self.post_check(
            post_process.StepTextEquals, "abandon roll", reason
        )

    def does_not_abandon(self) -> recipe_test_api.TestData:
        """Asserts that the roller didn't abandon the roll CL."""
        return self.post_check(post_process.DoesNotRun, "abandon roll")

    def checked_label(
        self,
        label: str,
        result: str,
        vote: str | None = None,
        iteration: int = 0,
    ) -> recipe_test_api.TestData:
        """Asserts that a `labels_to_wait_on` label was checked.

        Args:
            label: Name of the label, e.g. "Verified".
            result: Expected outcome of the check: "succeeded", "failed",
                "incomplete", or "no such label".
            vote: Expected vote status, e.g. "approved" or "rejected", if the
                label has a vote.
            iteration: Which poll of the CL the check happened in.
        """
        step = f"check for completion.check if done ({iteration}).check {label} label"
        data = self.post_check(post_process.MustRun, step) + self.post_check(
            post_process.StepSummaryEquals, step, result
        )
        if vote:
            data += self.post_check(
                post_process.StepSummaryEquals, f"{step}.status", vote
            )
        return data

    def checks_for_completion(self) -> recipe_test_api.TestData:
        """Asserts that the roller polled the CL for CQ completion."""
        return self.post_check(post_process.MustRun, "check for completion")

    def does_not_check_for_completion(self) -> recipe_test_api.TestData:
        """Asserts that the roller didn't poll the CL for CQ completion."""
        return self.post_check(post_process.DoesNotRun, "check for completion")

    def change_id_is_not(self, step: str, change_id: str) -> recipe_test_api.TestData:
        """Asserts that a `calculate Change-Id` step produced a different ID."""
        return self.post_check(_change_id_is_not, step, change_id)


def _change_id_is_not(
    check: Callable[..., bool],
    steps: post_process.StepODict,
    step: str,
    change_id: str,
) -> None:
    step_obj = steps[step]
    assert isinstance(step_obj, post_process_inputs.Step)
    check(step_obj.step_text != change_id)
