# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import base64
from contextlib import contextmanager
import json
from recipe_engine import recipe_api
from PB.go.chromium.org.luci.resultdb.proto.v1.test_result import TestStatus

# step_name must include all parents steps separated by | (pipe), this is the
# default for `step.name` e.g. parent|nested|step
LOGDOG_LINK_FORMAT = (
    "https://cr-buildbucket.appspot.com/log/{build_id}/{step_name}?log={log_name}"
)


def _build_summary_html(logs):
    links_html = [
        f'<li><a href="{value}" target="_blank">{key}</a></li>'
        for key, value in logs.items()
    ]
    return "<ul>" + "\n".join(links_html) + "</ul>"


class ReportedStepApi(recipe_api.RecipeApi):
    """ReportedStepApi is a wrapper for steps that can be threated as tests,
    i.e. they verify the code on some criteria, emit logs, can fail the build,
    etc. And whose results should be uploaded to resultdb"""

    def _status_to_test_result(self, step_status):
        status_map = {
            self.m.step.EXCEPTION: TestStatus.CRASH,
            self.m.step.INFRA_FAILURE: TestStatus.CRASH,
            self.m.step.FAILURE: TestStatus.FAIL,
            self.m.step.SUCCESS: TestStatus.PASS,
            # Note: copying from chromium/recipes-py/recipe_modules/step/api.py
            # Note: although recipes currently have this WARNING status, it's not
            # effecively hooked up to anything in the UI and is treated as SUCCESS.
            # crbug.com/854099
            self.m.step.WARNING: TestStatus.PASS,
        }
        return status_map.get(step_status, TestStatus.FAIL)

    def _logs_to_links(self, step):
        """Get the links to the logs uploaded to logdog.
        returns a new dict with the following shape:
        {
            "log_name_1": "https://link_to_log_name_1.com",
            "log_name_2": "https://link_to_log_name_2.com",
            ...
        }
        """

        log_links = {
            log_name: LOGDOG_LINK_FORMAT.format(
                build_id=self.m.buildbucket.build.id,
                step_name=step.name,
                log_name=log_name,
            )
            for log_name in step.presentation.logs.keys()
        }

        # Since stdout is not always included in the logs dict, make sure to
        # always have it as part of the summary of the test.
        if "stdout" not in log_links:
            log_links["stdout"] = LOGDOG_LINK_FORMAT.format(
                build_id=self.m.buildbucket.build.id,
                step_name=step.name,
                log_name="stdout",
            )

        return log_links

    def upload(self, test_id, step):
        step_name = f"{step.name_tokens[-1]} - upload to resultdb"

        if not self.m.resultdb.enabled:
            self.m.step.empty(
                step_name,
                status=self.m.step.INFRA_FAILURE,
                step_text="ResultDB integration was not enabled for this build",
                raise_on_failure=False,
            )
            return

        status = self._status_to_test_result(step.presentation.status)
        expected = status == TestStatus.PASS

        test_result = {
            "testId": test_id,
            "expected": expected,
            "summaryHtml": _build_summary_html(self._logs_to_links(step)),
            "status": TestStatus.Name(status),
        }

        cmd = [
            "vpython",
            self.resource("resultdb.py"),
            json.dumps({"testResults": [test_result]}),
        ]
        if not self.m.runtime.in_global_shutdown:
            self.m.step(
                f"{step.name_tokens[-1]} - upload to resultdb",
                self.m.resultdb.wrap(cmd),
            )
