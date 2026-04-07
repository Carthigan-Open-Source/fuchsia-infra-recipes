# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from __future__ import annotations

from dataclasses import dataclass

from google.protobuf import json_format

from recipe_engine import recipe_api

from PB.go.chromium.org.luci.swarming.proto.api_v2 import swarming as swarming_pb2

from RECIPE_MODULES.fuchsia.testsharder.api import Shard
from RECIPE_MODULES.recipe_engine.swarming.api import TaskRequest

SHARDS_FILENAME = "shards.json"
TASK_REQUESTS_FILENAME = "task_requests.json"
SKIPPED_SHARDS_FILENAME = "skipped_shards.json"
FILTERED_TASK_REQUESTS_FILENAME = "filtered_task_requests.json"
PRESUBMIT_RETRY_METADATA_FILENAME = "presubmit_retry_metadata.json"


@dataclass
class TestFiltererMetadata:
    shard_to_failed_tests_map: dict[str, list[str]]
    shards_with_tefmocheck_failures: list[str]

    def to_jsonish(self):
        return {
            "shard_to_failed_tests_map": self.shard_to_failed_tests_map,
            "shards_with_tefmocheck_failures": self.shards_with_tefmocheck_failures,
        }


class TestFiltererApi(recipe_api.RecipeApi):
    """API for interacting with the cmd line tool for presubmit retries."""

    def _convert_task_requests_to_jsonish(self, task_requests):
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

    def _convert_jsonish_to_task_requests(self, task_requests_json):
        task_requests = []
        for tr_json in task_requests_json:
            tr_proto = swarming_pb2.NewTaskRequest()
            json_format.ParseDict(tr_json, tr_proto)
            tr_dict = json_format.MessageToDict(
                tr_proto, preserving_proto_field_name=True
            )
            task_requests.append(self.m.swarming.task_request_from_jsonish(tr_dict))
        return task_requests

    def _write_shards_json(self, shards: list[Shard]):
        shards_path = self.m.path.start_dir / SHARDS_FILENAME
        self.m.file.write_json(
            "write shards json",
            shards_path,
            data=[s.to_jsonish() for s in shards],
            indent=2,
        )

    def _write_task_requests_json(self, task_requests: list[TaskRequest]):
        task_requests_path = self.m.path.start_dir / TASK_REQUESTS_FILENAME
        self.m.file.write_json(
            "write task requests json",
            task_requests_path,
            data=self._convert_task_requests_to_jsonish(task_requests),
            indent=2,
        )

    def _read_skipped_shards(self):
        skipped_shards_json = (
            self.m.file.read_json(
                "load skipped shards",
                self.m.path.start_dir / SKIPPED_SHARDS_FILENAME,
            )
            or []
        )
        return [self.m.testsharder.Shard.from_jsonish(s) for s in skipped_shards_json]

    def _read_filtered_task_requests(self):
        task_requests_json = (
            self.m.file.read_json(
                "load filtered task requests",
                self.m.path.start_dir / FILTERED_TASK_REQUESTS_FILENAME,
            )
            or []
        )
        return self._convert_jsonish_to_task_requests(task_requests_json)

    def _write_presubmit_retry_metadata(self, metadata: TestFiltererMetadata):
        metadata_path = self.m.path.start_dir / PRESUBMIT_RETRY_METADATA_FILENAME
        self.m.file.write_json(
            "write presubmit retry metadata",
            metadata_path,
            data=metadata.to_jsonish(),
            indent=2,
        )

    def generate_filtered_files(
        self,
        test_filterer_path: str,
        shards: list[Shard],
        task_requests: list[TaskRequest],
        has_reused_build_artifacts: bool = False,
        skip_previously_passed_test_shards: bool = False,
        skip_previously_passed_tests: bool = False,
        shards_to_failed_tests_map: dict[str, list[str]] | None = None,
        shards_with_tefmocheck_failures: list[str] | None = None,
    ) -> tuple[list[Shard], list[TaskRequest]]:
        """Generate filtered skipped shards and task requests."""
        self._write_shards_json(shards)
        self._write_task_requests_json(task_requests)
        self._write_presubmit_retry_metadata(
            TestFiltererMetadata(
                shards_to_failed_tests_map or {}, shards_with_tefmocheck_failures or []
            )
        )

        cmd = [test_filterer_path]
        if has_reused_build_artifacts:
            cmd.append("-has_reused_build_artifacts")
        if skip_previously_passed_test_shards:
            cmd.append("-skip_previously_passed_test_shards")
        if skip_previously_passed_tests:
            cmd.append("-skip_previously_passed_tests")
        cmd.extend(["-shards_json_path", SHARDS_FILENAME])
        cmd.extend(["-task_requests_json_path", TASK_REQUESTS_FILENAME])
        cmd.extend(["-skipped_shards_json_path", SKIPPED_SHARDS_FILENAME])
        cmd.extend(
            ["-filtered_task_requests_json_path", FILTERED_TASK_REQUESTS_FILENAME]
        )
        cmd.extend(
            ["-presubmit_retry_metadata_json_path", PRESUBMIT_RETRY_METADATA_FILENAME]
        )
        self.m.step(
            "calculate skipped shards and filtered task requests for presubmit retries",
            cmd,
        )

        return self._read_skipped_shards(), self._read_filtered_task_requests()
