# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import disk_util as disk_util_module
from RECIPE_MODULES.recipe_engine import (
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    disk_util: disk_util_module.API
    path: path_module.API
    properties: properties_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    disk_util: disk_util_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


def RunSteps(api: DEPS) -> None:
    arch = api.properties.get("architecture", "shared_cache")
    if api.properties.get("no_path"):
        path = None
    elif api.properties.get("whitespace_path"):
        path = "   "
    else:
        path = api.path.cache_dir / "incremental"
    api.disk_util.record_usage("record disk usage", path, architecture=arch)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.post_process(post_process.PropertyEquals, "disk_used_gb", 200.0)
        + api.post_process(post_process.PropertyEquals, "build_size_gb", 140.0)
        + api.post_process(
            post_process.PropertyEquals,
            "disk_cache_architecture",
            "shared_cache",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "[shared_cache] Build: 140.0 GB | FS: 200.0 GB / 2000.0 GB (10.0%)",
        )
    )

    yield (
        api.test("swarming_cache")
        + api.properties(architecture="swarming_cache")
        + api.post_process(
            post_process.PropertyEquals,
            "disk_cache_architecture",
            "swarming_cache",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("none_path")
        + api.properties(no_path=True)
        + api.post_process(post_process.DoesNotRun, "record disk usage")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("whitespace_path")
        + api.properties(whitespace_path=True)
        + api.post_process(post_process.DoesNotRun, "record disk usage")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("empty_fs_dict")
        + api.step_data(
            "record disk usage",
            stdout=api.raw_io.output_text(
                '{"path": "/p", "cache_architecture": "shared_cache", "exists": true, "build_size_gb": null, "filesystem": {}}'
            ),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "[shared_cache] No disk metrics available",
        )
        + api.post_process(post_process.StepWarning, "record disk usage")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("not_exists")
        + api.disk_util.mock_usage(
            "record disk usage",
            exists=False,
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "[shared_cache] Target path does not exist",
        )
        + api.post_process(post_process.StepWarning, "record disk usage")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("no_build_gb")
        + api.disk_util.mock_usage(
            "record disk usage",
            build_size_gb=None,
            used_gb=0.5,
            total_gb=1.0,
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "[shared_cache] FS: 0.5 GB / 1.0 GB (50.0%)",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("explicit_utilization")
        + api.disk_util.mock_usage(
            "record disk usage",
            used_gb=10.0,
            total_gb=100.0,
            free_gb=90.0,
            utilization_percent=15.0,
            build_size_bytes=1000,
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "[shared_cache] Build: 140.0 GB | FS: 10.0 GB / 100.0 GB (15.0%)",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("zero_total_gb")
        + api.disk_util.mock_usage(
            "record disk usage",
            used_gb=0.0,
            total_gb=0.0,
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "[shared_cache] Build: 140.0 GB | FS: 0.0 GB / 0.0 GB (0.0%)",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("no_metrics")
        + api.disk_util.mock_usage(
            "record disk usage",
            build_size_gb=None,
            used_gb=None,
            total_gb=None,
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "[shared_cache] No disk metrics available",
        )
        + api.post_process(post_process.StepWarning, "record disk usage")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("invalid_json")
        + api.step_data(
            "record disk usage",
            stdout=api.raw_io.output_text("not json at all"),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "Failed to parse disk usage",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("non_dict_json")
        + api.step_data(
            "record disk usage",
            stdout=api.raw_io.output_text('"some string"'),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "Failed to parse disk usage",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("step_failure")
        + api.step_data(
            "record disk usage",
            retcode=1,
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "Failed to query disk usage",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("build_size_only")
        + api.properties(architecture="clean_build")
        + api.disk_util.mock_usage(
            "record disk usage",
            architecture="clean_build",
            build_size_gb=50.0,
            used_gb=None,
            total_gb=None,
        )
        + api.post_process(
            post_process.StepTextEquals,
            "record disk usage",
            "[clean_build] Build: 50.0 GB",
        )
        + api.post_process(post_process.DropExpectation)
    )
