# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.go.chromium.org.luci.buildbucket.proto import (
    builder_common as builder_common_pb2,
)

DEPS = [
    "fuchsia/binary_size",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/raw_io",
]


def RunSteps(api):
    binary_sizes_json_input = api.path.start_dir / "binary_sizes.json"
    api.binary_size.check_budgets(
        "check budgets",
        binary_sizes_json_input,
    )
    api.binary_size.diff_ci(
        "size diff against ci",
        "https://fuchsia.googlesource.com/project",
        "basecommit",
        builder_common_pb2.BuilderID(
            project="fuchsia",
            bucket="ci",
            builder="size-builder",
        ),
        binary_sizes_json_input,
    )
    assembly_manifests_json = api.path.start_dir / "assembly_manifests.json"
    api.binary_size.diff_product_size(
        assembly_manifests_json,
        "https://fuchsia.googlesource.com/project",
        "basecommit",
        builder_common_pb2.BuilderID(
            project="fuchsia",
            bucket="ci",
            builder="size-builder",
        ),
        "ffx-assembly",
        api.path.start_dir,
    )


def GenTests(api):
    yield (
        api.test("basic")
        + api.step_data(
            "size diff against ci",
            api.json.output(
                {
                    "component_diffs": [
                        {
                            "name": "componentA",
                            "baseline_size": 16,
                            "size": 32,
                            "size_diff": 16,
                            "budget": 48,
                            "creep_budget": 8,
                            "budget_exceeded": False,
                            "creep_budget_exceeded": True,
                        },
                    ],
                    "creep_budget_exceeded": True,
                    "baseline_build_id": 123456,
                }
            ),
        )
    )

    yield (
        api.test("budget_checks_failed", status="FAILURE")
        + api.step_data(
            "check budgets",
            stderr=api.raw_io.output_text("componentA size exceeds budget by 8 bytes"),
            retcode=1,
        )
    )

    yield (
        api.test("ci_build_not_successful")
        + api.step_data(
            "size diff against ci",
            retcode=20,
        )
    )
