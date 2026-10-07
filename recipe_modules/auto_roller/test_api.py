# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Sequence
from typing import Any

from google.protobuf import json_format as jsonpb

from recipe_engine import recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb,
    builds_service as builds_service_pb,
    common as common_pb,
)
from PB.recipe_modules.fuchsia.auto_roller.options import Options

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
    def Options(self, **kwargs: Any) -> Options:
        return jsonpb.ParseDict(kwargs, Options())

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
        self, tryjob_msgs: Sequence[build_pb.Build]
    ) -> recipe_test_api.TestData:
        responses = [{"schedule_build": m} for m in tryjob_msgs]
        return self.m.buildbucket.simulated_schedule_output(
            batch_response=builds_service_pb.BatchResponse(responses=responses),
            step_name="trigger tryjobs.schedule",
        )

    def collect_tryjobs(
        self, tryjob_msgs: Sequence[build_pb.Build]
    ) -> recipe_test_api.TestData:
        return self.m.buildbucket.simulated_collect_output(
            tryjob_msgs,
            step_name="collect tryjobs.collect",
        )
