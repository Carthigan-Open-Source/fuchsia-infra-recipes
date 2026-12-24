# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, cast

from recipe_engine import config_types, recipe_api, step_data, util as recipe_util

from PB.go.chromium.org.luci.resultdb.proto.v1.failure_reason import FailureReason
from PB.go.chromium.org.luci.resultdb.proto.v1.test_result import TestResult

if TYPE_CHECKING:
    from . import DEPS

# step_name must include all parents steps separated by | (pipe), this is the
# default for `step.name` e.g. parent|nested|step
LOGDOG_LINK_FORMAT = (
    "https://cr-buildbucket.appspot.com/log/{build_id}/{step_name}?log={log_name}"
)


def _build_summary_html(logs: Mapping[str, str]) -> str:
    """
    input: A dict with the following shape
    {
        "log_name": "log_link.com",
        "log_name2": "log_link.com2",
        ...
    }
    """
    links_html = [
        f'<li><a href="{value}" target="_blank">{key}</a></li>'
        for key, value in logs.items()
    ]
    return "<ul>" + "\n".join(links_html) + "</ul>"


def _truncate_bytes(s: str, max_bytes: int, suffix: bytes = b"... [truncated]") -> str:
    b = s.encode("utf-8")
    if len(b) <= max_bytes:
        return s
    max_bytes -= len(suffix)
    b = b[:max_bytes]
    return b.decode("utf-8", errors="ignore") + suffix.decode("utf-8")


class PreparedStep:
    """Represents a step that will be uploaded to resultdb."""

    def __init__(
        self,
        api: DEPS,
        test_id: str,
        step: step_data.StepData,
        resultdb_resource: config_types.Path,
    ) -> None:
        self._api = api
        self._test_id = test_id
        self._step = step
        self._test_status: TestResult.Status | None = None
        self._failure_reason: FailureReason | None = None
        self._resultdb_resource = resultdb_resource
        logs = list(step.presentation.logs.keys())

        # stdout is not always part of the `presentation.logs`.
        # This line is making sure to always include it.
        logs.append("stdout")
        self._logs = logs
        self._artifacts: dict[str, str | list[str]] = {}

    def set_test_status(
        self,
        new_status: TestResult.Status,
        failure_reason: FailureReason | None = None,
    ) -> None:
        """
        Sets the test result status to the provided argument. If test status is
        set it will take priority over the step status.

        Args:
            new_status (TestResult.Status): Status for the test result.
            failure_reason (FailureReason|None): Failure reason for the test
                result. Required if the test result is FAILED.
        """
        if new_status == TestResult.Status.FAILED:
            assert failure_reason, "failure reason is required for failed results"
            assert failure_reason.kind, (
                "failure reason kind is required for failed results"
            )
        if failure_reason and failure_reason.errors:
            if failure_reason.errors[0].message:
                failure_reason.errors[0].message = _truncate_bytes(
                    failure_reason.errors[0].message, 1024
                )
        self._test_status = new_status
        self._failure_reason = failure_reason

    def add_log(self, log_name: str) -> None:
        """
        Adds a log that will link to logdog.

        The user of this method must
        ensure that the log being linked exists.

        Args:
            log_name (str)
        """
        self._logs.append(log_name)

    def add_artifact(
        self, artifact_name: str, artifact_content: str | list[str]
    ) -> None:
        """
        Adds an artifact and its contents to be uploaded as part of the reported
        step.

        Args:
            artifact_name (str): name of the artifact as it will be displayed in
            the test results ui

            artifact_content (str | list(str)): The content of the artifact
        """
        self._artifacts[artifact_name] = artifact_content

    def upload(self) -> None:
        """
        Uploads the prepared_step to resultdb.

        This operation creates a step at the current nesting level.
        Logs set in the prepared step are linked as part of the summary.
        """
        step_name = f"{self._step.name_tokens[-1]} - upload to resultdb"

        if not self._api.resultdb.enabled:
            self._api.step.empty(
                step_name,
                status=self._api.step.INFRA_FAILURE,
                step_text="ResultDB integration was not enabled for this build",
                raise_on_failure=False,
            )
            return

        cmd: list[config_types.Path | recipe_util.Placeholder | str] = [
            "python3",
            self._resultdb_resource,
            cast(
                str,
                self._api.proto.encode(self._as_test_result(), self._api.proto.JSONPB),
            ),
        ]

        for name, contents in self._artifacts.items():
            cmd.extend(["--artifact", name, self._artifact_to_raw_input(contents)])

        if not self._api.runtime.in_global_shutdown:
            self._api.step(
                step_name,
                self._api.resultdb.wrap(cmd),
                infra_step=True,
            )

    def _logs_to_links(self) -> dict[str, str]:
        """Get the links to the logs uploaded to logdog.
        returns a new dict with the following shape:
        {
            "log_name_1": "https://link_to_log_name_1.com",
            "log_name_2": "https://link_to_log_name_2.com",
            ...
        }
        """

        return {
            log_name: LOGDOG_LINK_FORMAT.format(
                build_id=self._api.buildbucket.build.id,
                step_name=self._step.name,
                log_name=log_name,
            )
            for log_name in self._logs
        }

    def _as_test_result(self) -> TestResult:
        if self._test_status is not None:
            return TestResult(
                test_id=self._test_id,
                summary_html=_build_summary_html(self._logs_to_links()),
                status_v2=self._test_status,
                failure_reason=self._failure_reason,
            )

        status_map: dict[
            str | None, tuple[TestResult.Status, FailureReason.Kind | None]
        ] = {
            self._api.step.EXCEPTION: (
                TestResult.Status.FAILED,
                FailureReason.Kind.CRASH,
            ),
            self._api.step.INFRA_FAILURE: (
                TestResult.Status.FAILED,
                FailureReason.Kind.CRASH,
            ),
            self._api.step.FAILURE: (
                TestResult.Status.FAILED,
                FailureReason.Kind.ORDINARY,
            ),
            self._api.step.SUCCESS: (TestResult.Status.PASSED, None),
            # Note: copying from chromium/recipes-py/recipe_modules/step/api.py
            # Note: although recipes currently have this WARNING status, it's not
            # effectively hooked up to anything in the UI and is treated as SUCCESS.
            # crbug.com/854099
            self._api.step.WARNING: (TestResult.Status.PASSED, None),
        }
        status, failure_reason_kind = status_map.get(
            self._step.presentation.status,
            (TestResult.Status.FAILED, FailureReason.Kind.ORDINARY),
        )
        failure_reason = (
            FailureReason(kind=failure_reason_kind)
            if failure_reason_kind is not None
            else None
        )

        return TestResult(
            test_id=self._test_id,
            summary_html=_build_summary_html(self._logs_to_links()),
            status_v2=status,
            failure_reason=failure_reason,
        )

    def _artifact_to_raw_input(
        self, artifact_content: str | list[str]
    ) -> recipe_util.InputPlaceholder:
        content = artifact_content
        if isinstance(artifact_content, list):
            content = "\n".join(artifact_content)

        return self._api.raw_io.input_text(content)


class ReportedStepApi(recipe_api.RecipeApi):
    """ReportedStepApi is a wrapper for steps that can be treated as tests,
    i.e. they verify the code on some criteria, emit logs, can fail the build,
    etc. And whose results should be uploaded to resultdb"""

    m: DEPS

    def prepare_step(self, test_id: str, step: step_data.StepData) -> PreparedStep:
        """
        Use this function when you want to upload a step but need to attach
        logs or artifacts before it gets uploaded. e.g. Attach the failure
        reason of the build step.
        Args:
            test_id (str): test id to be used by resultdb.
            step (StepData): The step as returned by calling api.step.

        returns:
            PreparedStep
        """
        return PreparedStep(self.m, test_id, step, self.resource("resultdb.py"))

    def upload(self, test_id: str, step: step_data.StepData) -> None:
        """
        Uploads the step to resultdb.
        Logs set in the step are linked as part of the summary.

        Args:
            test_id (str): test id to be used by resultdb.
            step (StepData): The step as returned by calling api.step.
        """

        prepared_step = self.prepare_step(test_id, step)
        prepared_step.upload()
