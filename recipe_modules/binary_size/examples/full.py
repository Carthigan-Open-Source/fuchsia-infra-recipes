# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY3"

from PB.go.chromium.org.luci.buildbucket.proto import builder as builder_pb2

DEPS = [
    "fuchsia/binary_size",
    "fuchsia/status_check",
    "recipe_engine/json",
    "recipe_engine/path",
]


def RunSteps(api):
    api.binary_size.diff_ci(
        "size diff against ci",
        "https://fuchsia.googlesource.com/project",
        "basecommit",
        builder_pb2.BuilderID(
            project="fuchsia",
            bucket="ci",
            builder="size-builder",
        ),
        api.path["start_dir"].join("binary_sizes.json"),
    )


def GenTests(api):
    yield (
        api.status_check.test("basic")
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
        api.status_check.test("ci_build_not_successful")
        + api.step_data(
            "size diff against ci",
            retcode=2,
        )
    )
