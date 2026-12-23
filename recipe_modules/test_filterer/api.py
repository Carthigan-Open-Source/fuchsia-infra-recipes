# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from google.protobuf import json_format

from recipe_engine import config_types, recipe_api

from PB.go.chromium.org.luci.swarming.proto.api_v2 import swarming as swarming_pb2

from RECIPE_MODULES.fuchsia.testsharder.api import Shard
from RECIPE_MODULES.recipe_engine.swarming.api import TaskRequest

if TYPE_CHECKING:
    from . import DEPS, TEST_API


@dataclass
class TestFiltererMetadata:
    shard_to_failed_tests_map: dict[str, list[str]]
    shards_with_tefmocheck_failures: list[str]
    target_tests: list[str] = field(default_factory=list)

    def to_jsonish(self) -> dict[str, Any]:
        return {
            "shard_to_failed_tests_map": self.shard_to_failed_tests_map,
            "shards_with_tefmocheck_failures": self.shards_with_tefmocheck_failures,
            "target_tests": self.target_tests,
        }


class TestFiltererApi(recipe_api.RecipeApi):
    """API for interacting with the cmd line tool for presubmit retries."""

    m: DEPS
    test_api: TEST_API

    def _convert_task_requests_to_jsonish(
        self, task_requests: Iterable[TaskRequest]
    ) -> list[dict[str, Any]]:
        task_requests_json = []
        for tr in task_requests:
            req_dict = tr.to_jsonish()
            req_proto = swarming_pb2.NewTaskRequest()
            json_format.ParseDict(req_dict, req_proto)
            out_dict = json_format.MessageToDict(
                req_proto, preserving_proto_field_name=True, use_integers_for_enums=True
            )
            task_requests_json.append(out_dict)
        return task_requests_json

    def _convert_jsonish_to_task_requests(
        self, task_requests_json: Iterable[dict[str, Any]]
    ) -> list[TaskRequest]:
        task_requests = []
        for tr_json in task_requests_json:
            tr_proto = swarming_pb2.NewTaskRequest()
            json_format.ParseDict(tr_json, tr_proto)
            tr_dict = json_format.MessageToDict(
                tr_proto, preserving_proto_field_name=True
            )
            task_requests.append(self.m.swarming.task_request_from_jsonish(tr_dict))
        return task_requests

    def generate_filtered_files(
        self,
        test_filterer_path: config_types.Path | str,
        shards: list[Shard],
        task_requests: list[TaskRequest],
        has_reused_build_artifacts: bool = False,
        skip_previously_passed_test_shards: bool = False,
        skip_previously_passed_tests: bool = False,
        shards_to_failed_tests_map: dict[str, list[str]] | None = None,
        shards_with_tefmocheck_failures: list[str] | None = None,
        target_tests: list[str] | None = None,
    ) -> tuple[list[Shard], list[TaskRequest]]:
        """Generate filtered skipped shards and task requests."""

        cmd: list[Any] = [test_filterer_path]
        if has_reused_build_artifacts:
            cmd.append("-has_reused_build_artifacts")
        if skip_previously_passed_test_shards:
            cmd.append("-skip_previously_passed_test_shards")
        if skip_previously_passed_tests:
            cmd.append("-skip_previously_passed_tests")

        cmd.extend(
            [
                "-shards_json_path",
                self.m.json.input([s.to_jsonish() for s in shards]),
                "-task_requests_json_path",
                self.m.json.input(
                    self._convert_task_requests_to_jsonish(task_requests)
                ),
                "-skipped_shards_json_path",
                self.m.json.output(name="skipped_shards"),
                "-filtered_task_requests_json_path",
                self.m.json.output(name="filtered_task_requests"),
                "-presubmit_retry_metadata_json_path",
                self.m.json.input(
                    TestFiltererMetadata(
                        shards_to_failed_tests_map or {},
                        shards_with_tefmocheck_failures or [],
                        target_tests or [],
                    ).to_jsonish()
                ),
            ]
        )

        step_result = self.m.step("check for skippable tests", cmd)

        skipped_shards = [
            self.m.testsharder.Shard.from_jsonish(s)
            for s in step_result.json.outputs["skipped_shards"]
        ]
        filtered_task_requests = self._convert_jsonish_to_task_requests(
            step_result.json.outputs["filtered_task_requests"]
        )

        return skipped_shards, filtered_task_requests
