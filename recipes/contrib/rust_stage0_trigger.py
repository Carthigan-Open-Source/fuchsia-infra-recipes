# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for triggering rust stage0 builders"""

from __future__ import annotations

import re

from google.protobuf import timestamp_pb2
from PB.go.chromium.org.luci.buildbucket.proto import (
    builder_common as builder_common_pb2,
    builds_service as builds_service_pb2,
    common as common_pb2,
)

from PB.recipes.fuchsia.contrib.rust_stage0_trigger import InputProperties

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/gitiles",
    "fuchsia/toml",
    "recipe_engine/buildbucket",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/swarming",
    "recipe_engine/time",
    "recipe_engine/url",
]
PROPERTIES = InputProperties

DEFAULT_RUST_REPO = "https://rust.googlesource.com/rust-lang/rust"

_SECONDS_PER_MONTH = 24 * 3600 * 30


def RunSteps(api, props):
    if not props.remote:
        props.remote = DEFAULT_RUST_REPO
    if not props.revision:
        props.revision = "master"
    if not props.bucket:
        props.bucket = api.buildbucket.build.builder.bucket
    if not props.timeout_secs:
        # Default to 2hrs to accommodate with schedule delays
        # due to competing for resources.
        props.timeout_secs = 3600 * 2

    url_list = props.remote[props.remote.index("://") + len("://") :].split(
        "/", maxsplit=1
    )
    host = url_list[0]
    project = url_list[1]
    stage0_file = api.gitiles.fetch(
        host=host,
        project=project,
        path="src/stage0",
        ref=props.revision,
        step_name="fetch sdk cmake generator",
        test_data=b"compiler_date=01-01-1970\ncompiler_version=beta\n",
    ).decode()
    api.step.empty("present").presentation.logs["stdout"] = stage0_file
    stage0_date_re = re.compile("compiler_date=(.*)")
    stage0_version_re = re.compile("compiler_version=(.*)")
    stage0_date = stage0_date_re.search(stage0_file).group(1)
    stage0_version = stage0_version_re.search(stage0_file).group(1)
    api.url.get_file(
        f"https://static.rust-lang.org/dist/{stage0_date}/channel-rust-{stage0_version}.toml",
        "stage0.toml",
        "download corresponding rust manifest",
    )
    stage0_rust_commit_hash = api.toml.read_file(
        "parse commit_hash from manifest",
        "stage0.toml",
        test_data={"pkg": {"rust": {"git_commit_hash": "abad1dea"}}},
    )["pkg"]["rust"]["git_commit_hash"]
    gitiles_commit = common_pb2.GitilesCommit(
        host=host,
        project=project,
        id=stage0_rust_commit_hash,
        # The stage0 revision can come from either beta or stable branch.
        # However, it appears the recipe git checkout logic will not consume
        # the 'ref' field. Therefore, set it to 'beta' for simplicity for now.
        ref="refs/heads/beta",
    )
    api.step.empty(f"stage0 revision {stage0_rust_commit_hash}")
    bucket = props.bucket.removesuffix(".shadow")
    if not find_already_built(
        api,
        stage0_rust_commit_hash,
        bucket,
        props.triggers,
    ):
        build_results = api.buildbucket.run(
            schedule_build_requests=[
                api.buildbucket.schedule_request(
                    builder,
                    bucket=bucket,
                    swarming_parent_run_id=api.swarming.task_id,
                    gitiles_commit=gitiles_commit,
                )
                for builder in props.triggers
            ],
            timeout=props.timeout_secs,
        )
        api.buildbucket_util.display_builds(
            step_name="display builds", builds=build_results, raise_on_failure=True
        )


# TODO(haowei): make it part of a module.
def find_already_built(api, revision, bucket, builders):
    now = int(api.time.time())
    # stage0 in primary branch are usually updated once per month
    time_range = common_pb2.TimeRange(
        start_time=timestamp_pb2.Timestamp(seconds=now - _SECONDS_PER_MONTH),
        end_time=timestamp_pb2.Timestamp(seconds=now),
    )
    existing_builds = api.buildbucket.search_with_multiple_predicates(
        predicate=[
            builds_service_pb2.BuildPredicate(
                builder=builder_common_pb2.BuilderID(
                    project=api.buildbucket.build.builder.project,
                    bucket=bucket,
                    builder=builder,
                ),
                create_time=time_range,
                include_experimental=True,
            )
            for builder in builders
        ],
        step_name="check scheduled tasks",
    )
    return revision in {b.input.gitiles_commit.id for b in existing_builds}


def GenTests(api):
    default_properties = api.properties(
        triggers=["rust-stage0-linux-x64"],
    )
    shadow_properties = api.properties(
        triggers=["rust-stage0-linux-x64"],
        bucket="toolchain.ci.shadow",
    )
    yield api.buildbucket_util.test("default") + default_properties
    yield api.buildbucket_util.test("shadow") + shadow_properties
