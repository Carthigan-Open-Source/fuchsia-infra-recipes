# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    test_filterer as test_filterer_module,
    testsharder as testsharder_module,
)
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    properties: properties_module.API
    test_filterer: test_filterer_module.API
    testsharder: testsharder_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    test_filterer: test_filterer_module.TEST_API


SHARDS = [
    {
        "name": "unaffected:NUC",
        "skippable": True,
        "env_name": "NUC-x64",
        "environment": {"dimensions": {"device_type": "NUC", "cpu": "x64"}},
        "targets_fuchsia": True,
        "host_cpu": "NUC",
        "summary_if_skipped": {
            "tests": [
                {
                    "name": "test1",
                    "result": "SKIP",
                },
            ],
        },
        "tests": [
            {
                "name": "test1",
                "result": "SKIP",
            },
            {
                "name": "test2",
                "result": "SKIP",
            },
        ],
    }
]

FILTERED_TASK_REQUESTS = [
    {
        "name": "NUC|builder",
        "priority": 200,
        "realm": "turquoise:global.try",
        "service_account": "fake-service-account@fuchsia-infra.iam.gserviceaccount.com",
        "tags": [
            "board:boards/nuc.gni",
            "build_type:debug",
            "buildbucket_bucket:global.try",
            "buildbucket_builder:bringup.nuc-x64",
            "is_boot_test:false",
            "test_environment_name:NUC-x64",
        ],
        "task_slices": [
            {
                "expiration_secs": 3600,
                "properties": {
                    "cas_input_root": {
                        "cas_instance": "projects/chrome-swarming/instances/default_instance",
                        "digest": {
                            "hash": "ffdc976cc20f2c9bdf4a7dfc4a64fdf1baf01f3b646469d78d42389b3a461751",
                            "size_bytes": 159,
                        },
                    },
                    "execution_timeout_secs": 1796,
                    "grace_period_secs": 30,
                    "idempotent": False,
                    "io_timeout_secs": 420,
                    "containment": {"containment_type": 1},
                    "dimensions": [
                        {"key": "cpu", "value": "x64"},
                        {"key": "kvm", "value": "1"},
                        {"key": "os", "value": "Debian"},
                        {"key": "pool", "value": "fuchsia.tests"},
                    ],
                },
                "wait_for_capacity": True,
            }
        ],
    },
    {
        "name": "NUC-(1)|builder",
        "priority": 200,
        "realm": "turquoise:global.try",
        "service_account": "fake-service-account@fuchsia-infra.iam.gserviceaccount.com",
        "tags": [
            "board:boards/nuc.gni",
            "build_type:debug",
            "buildbucket_bucket:global.try",
            "buildbucket_builder:bringup.nuc-asan",
            "is_boot_test:false",
            "test_environment_name:QEMU-x64",
        ],
        "task_slices": [
            {
                "expiration_secs": 3600,
                "properties": {
                    "cas_input_root": {
                        "cas_instance": "projects/chrome-swarming/instances/default_instance",
                        "digest": {
                            "hash": "ffdc976cc20f2c9bdf4a7dfc4a64fdf1baf01f3b646469d78d42389b3a461751",
                            "size_bytes": 159,
                        },
                    },
                    "execution_timeout_secs": 1796,
                    "grace_period_secs": 30,
                    "idempotent": False,
                    "io_timeout_secs": 420,
                    "containment": {"containment_type": 0},
                    "dimensions": [
                        {"key": "cpu", "value": "arm64"},
                        {"key": "kvm", "value": "1"},
                        {"key": "os", "value": "Debian"},
                        {"key": "pool", "value": "fuchsia.tests"},
                    ],
                },
                "wait_for_capacity": True,
            }
        ],
    },
    {
        "name": "NUC-(2)|builder",
        "priority": 200,
        "realm": "turquoise:global.try",
        "service_account": "fake-service-account@fuchsia-infra.iam.gserviceaccount.com",
        "tags": [
            "board:boards/nuc.gni",
            "build_type:debug",
            "buildbucket_bucket:global.try",
            "buildbucket_builder:bringup.nuc-asan",
            "is_boot_test:false",
            "test_environment_name:QEMU-x64",
        ],
        "task_slices": [
            {
                "expiration_secs": 3600,
                "properties": {
                    "cas_input_root": {
                        "cas_instance": "projects/chrome-swarming/instances/default_instance",
                        "digest": {
                            "hash": "ffdc976cc20f2c9bdf4a7dfc4a64fdf1baf01f3b646469d78d42389b3a461751",
                            "size_bytes": 159,
                        },
                    },
                    "execution_timeout_secs": 1796,
                    "grace_period_secs": 30,
                    "idempotent": False,
                    "io_timeout_secs": 420,
                    "containment": {"containment_type": 2},
                    "dimensions": [
                        {"key": "cpu", "value": "arm64"},
                        {"key": "kvm", "value": "1"},
                        {"key": "os", "value": "Debian"},
                        {"key": "pool", "value": "fuchsia.tests"},
                    ],
                },
                "wait_for_capacity": True,
            }
        ],
    },
    {
        "name": "NUC-(3)|builder",
        "priority": 200,
        "realm": "turquoise:global.try",
        "service_account": "fake-service-account@fuchsia-infra.iam.gserviceaccount.com",
        "tags": [
            "board:boards/nuc.gni",
            "build_type:debug",
            "buildbucket_bucket:global.try",
            "buildbucket_builder:bringup.nuc-asan",
            "is_boot_test:false",
            "test_environment_name:QEMU-x64",
        ],
        "task_slices": [
            {
                "expiration_secs": 3600,
                "properties": {
                    "cas_input_root": {
                        "cas_instance": "projects/chrome-swarming/instances/default_instance",
                        "digest": {
                            "hash": "ffdc976cc20f2c9bdf4a7dfc4a64fdf1baf01f3b646469d78d42389b3a461751",
                            "size_bytes": 159,
                        },
                    },
                    "execution_timeout_secs": 1796,
                    "grace_period_secs": 30,
                    "idempotent": False,
                    "io_timeout_secs": 420,
                    "containment": {"containment_type": 3},
                    "dimensions": [
                        {"key": "cpu", "value": "arm64"},
                        {"key": "kvm", "value": "1"},
                        {"key": "os", "value": "Debian"},
                        {"key": "pool", "value": "fuchsia.tests"},
                    ],
                },
                "wait_for_capacity": True,
            }
        ],
    },
]

SHARDS_TO_FAILED_TESTS_MAP = {
    "NUC-(1)|builder": ["test1", "test2"],
    "NUC-(2)|builder": ["test3", "test4"],
    "NUC-(3)|builder": ["test5", "test6"],
}

SHARDS_WITH_TEFMOCHECK_FAILURES = ["NUC-(1)|builder", "NUC-(2)|builder"]


def RunSteps(api: DEPS) -> None:
    api.test_filterer.generate_filtered_files(
        test_filterer_path="test_filterer_path",
        shards=[api.testsharder.Shard.from_jsonish(s) for s in SHARDS],
        task_requests=api.test_filterer._convert_jsonish_to_task_requests(
            FILTERED_TASK_REQUESTS
        ),
        has_reused_build_artifacts=True,
        skip_previously_passed_test_shards=True,
        skip_previously_passed_tests=True,
        shards_to_failed_tests_map=SHARDS_TO_FAILED_TESTS_MAP,
        shards_with_tefmocheck_failures=SHARDS_WITH_TEFMOCHECK_FAILURES,
        target_tests=api.properties.get("target_tests"),
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.properties(target_tests=["test1"])
        + api.test_filterer.mock_generate_filtered_files(
            nesting="",
            skipped_shards=SHARDS,
            filtered_task_requests=FILTERED_TASK_REQUESTS,
        )
    )
