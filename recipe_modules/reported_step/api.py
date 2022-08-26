# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import base64
from contextlib import contextmanager
import json
from recipe_engine import recipe_api
from PB.go.chromium.org.luci.resultdb.proto.v1.test_result import TestStatus


def _logs_to_artifacts(logs):
    """Convert the logs from step_result.presentation into a string"""
    result = {}
    # TODO: log can be a list of strings, not necessarily a single string.
    # https://fxrev.dev/702632
    for key, log in logs.items():
        log_bytes = base64.b64encode(log.encode())
        result[key] = {"contents": log_bytes.decode()}
    return result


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
            "status": TestStatus.Name(status),
            "artifacts": _logs_to_artifacts(step.presentation.logs),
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
