# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for triggering rust stage0 builders"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, MutableSequence
from dataclasses import dataclass

from google.protobuf import timestamp_pb2

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builder_common as builder_common_pb2,
    builds_service as builds_service_pb2,
    common as common_pb2,
)
from PB.recipes.fuchsia.contrib.rust_stage0_trigger import (
    InputProperties,
    TriggeringMode,
)

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gitiles as gitiles_module,
    raw_result as raw_result_module,
    toml as toml_module,
    toolchain as toolchain_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    json as json_module,
    properties as properties_module,
    step as step_module,
    swarming as swarming_module,
    time as time_module,
    url as url_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    cipd: cipd_module.API
    gitiles: gitiles_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    swarming: swarming_module.API
    time: time_module.API
    toml: toml_module.API
    toolchain: toolchain_module.API
    url: url_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

DEFAULT_RUST_REPO = "https://rust.googlesource.com/rust-lang/rust"

_SECONDS_PER_MONTH = 24 * 3600 * 30

STAGE0_PLATFORMS = [
    "linux-amd64",
    "linux-arm64",
    "mac-amd64",
    "mac-arm64",
    "windows-amd64",
]

STAGE0_LOOKUP_DEPTH = 20


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    if not props.remote:
        props.remote = DEFAULT_RUST_REPO
    if not props.revision:
        props.revision = "main"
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

    stage0_rust_commit_hash = read_stage0_git_revision(
        api, host, project, props.revision
    )
    api.step.empty(f"stage0 revision {stage0_rust_commit_hash}")
    bucket = props.bucket.removesuffix(".shadow")

    if props.triggering_mode in (
        TriggeringMode.REGULAR_MODE_STOP_IF_ALREADY_SCHEDULED,
        TriggeringMode.REGULAR_MODE_STOP_IF_ALREADY_IN_CIPD,
    ):
        stage0_of_stage0_revision = read_stage0_git_revision(
            api, host, project, stage0_rust_commit_hash
        )
        if not find_already_built_cipd(api, revision=stage0_of_stage0_revision):
            api.step.empty(
                "WARNING: the stage0 toolchain of the current stage0 is missing in CIPD. Some triggered builders will fail. Please use BOOTSTRAP_MODE if needed"
            )
        if (
            props.triggering_mode
            == TriggeringMode.REGULAR_MODE_STOP_IF_ALREADY_SCHEDULED
        ):
            if not find_already_built(
                api,
                stage0_rust_commit_hash,
                bucket,
                props.triggers,
            ):
                trigger_stage0_builders(
                    api,
                    host=host,
                    project=project,
                    bucket=bucket,
                    builders=props.triggers,
                    revision=stage0_rust_commit_hash,
                    timeout_secs=props.timeout_secs,
                )
        elif (
            props.triggering_mode == TriggeringMode.REGULAR_MODE_STOP_IF_ALREADY_IN_CIPD
        ):
            if not find_already_built_cipd(
                api,
                stage0_rust_commit_hash,
            ):
                trigger_stage0_builders(
                    api,
                    host=host,
                    project=project,
                    bucket=bucket,
                    builders=props.triggers,
                    revision=stage0_rust_commit_hash,
                    timeout_secs=props.timeout_secs,
                )
    elif props.triggering_mode in (
        TriggeringMode.BOOTSTRAP_MODE_FROM_STAGE0_FILE,
        TriggeringMode.BOOTSTRAP_MODE_CHAIN,
    ):
        bootstrap_chain = []
        if props.triggering_mode == TriggeringMode.BOOTSTRAP_MODE_CHAIN:
            if stage0_rust_commit_hash not in props.bootstrap_chain:
                bootstrap_chain = [stage0_rust_commit_hash]
            bootstrap_chain.extend(props.bootstrap_chain)

        elif props.triggering_mode == TriggeringMode.BOOTSTRAP_MODE_FROM_STAGE0_FILE:
            bootstrap_chain = [stage0_rust_commit_hash]
            if not lookup_stage0_chain_recursively(
                api,
                host=host,
                project=project,
                bootstrap_chain=bootstrap_chain,
                max_depth=STAGE0_LOOKUP_DEPTH,
            ):
                api.step.empty("stage0 chain", step_text=str(bootstrap_chain))
                raise api.step.StepFailure("Stage0 chain is longer than max length")
        api.step.empty("stage0 chain", step_text=str(bootstrap_chain))
        for revision in reversed(bootstrap_chain):
            if not find_already_built_cipd(api, revision):
                trigger_stage0_builders(
                    api,
                    host=host,
                    project=project,
                    bucket=bucket,
                    builders=props.triggers,
                    revision=revision,
                    timeout_secs=props.timeout_secs,
                )
    if props.next_stage_builders and props.next_stage_builders_bucket:
        api.toolchain.trigger_toolchain_build(
            toolchain_name="rust-stage0",
            builders=props.next_stage_builders,
            bucket=props.next_stage_builders_bucket,
            gitiles_repository=props.remote,
            gitiles_revision=props.revision,
            step_name="Trigger next stage builders",
            use_trigger=True,
        )


def lookup_stage0_chain_recursively(
    api: DEPS,
    host: str,
    project: str,
    bootstrap_chain: MutableSequence[str],
    max_depth: int,
) -> bool:
    with api.step.nest("lookup stage0 recursively"):
        while max_depth > 0:
            max_depth -= 1
            current_revision = bootstrap_chain[-1]
            if not find_already_built_cipd(api, current_revision):
                stage0_revision = read_stage0_git_revision(
                    api, host, project, current_revision
                )
                bootstrap_chain.append(stage0_revision)
            else:
                return True
        return False


def trigger_stage0_builders(
    api: DEPS,
    host: str,
    project: str,
    bucket: str,
    builders: Iterable[str],
    revision: str,
    timeout_secs: int,
) -> None:
    with api.step.nest(f"trigger stage0 builders with revision {revision}"):
        gitiles_commit = common_pb2.GitilesCommit(
            host=host,
            project=project,
            id=revision,
            # The stage0 revision can come from either beta or stable branch.
            # However, it appears the recipe git checkout logic will not consume
            # the 'ref' field. Therefore, set it to 'beta' for simplicity for now.
            ref="refs/heads/beta",
        )
        build_results = api.buildbucket.run(
            schedule_build_requests=[
                api.buildbucket.schedule_request(
                    builder,
                    bucket=bucket,
                    swarming_parent_run_id=api.swarming.task_id,
                    gitiles_commit=gitiles_commit,
                )
                for builder in builders
            ],
            timeout=timeout_secs,
        )
        api.buildbucket_util.display_builds(
            step_name="display builds", builds=build_results, raise_on_failure=False
        )
        # TODO: Only retry the failed build instead of the
        # entire set of builders.
        failure_detected = False
        for result in build_results:
            # Ignore windows builder failures as we always use upstream stage0 prebuilts on Windows.
            if result.status != common_pb2.SUCCESS and (
                "windows" not in result.builder.builder
            ):
                failure_detected = True
        if failure_detected:
            build_results = api.buildbucket.run(
                schedule_build_requests=[
                    api.buildbucket.schedule_request(
                        builder,
                        bucket=bucket,
                        swarming_parent_run_id=api.swarming.task_id,
                        gitiles_commit=gitiles_commit,
                    )
                    for builder in builders
                ],
                timeout=timeout_secs,
            )
            api.buildbucket_util.display_builds(
                step_name="display builds", builds=build_results, raise_on_failure=True
            )


def read_stage0_git_revision(api: DEPS, host: str, project: str, revision: str) -> str:
    with api.step.nest(f"read stage0 revision from {revision}"):
        stage0_file = api.gitiles.fetch(
            host=host,
            project=project,
            path="src/stage0",
            ref=revision,
            step_name=f"fetch stage0 file from {revision}",
            test_data=b"compiler_date=01-01-1970\ncompiler_version=beta\n",
        ).decode()
        api.step.empty("present").presentation.logs["stdout"] = stage0_file
        stage0_date_re = re.compile("compiler_date=(.*)")
        stage0_version_re = re.compile("compiler_version=(.*)")
        stage0_date_match = stage0_date_re.search(stage0_file)
        assert stage0_date_match is not None
        stage0_date = stage0_date_match.group(1)
        stage0_version_match = stage0_version_re.search(stage0_file)
        assert stage0_version_match is not None
        stage0_version = stage0_version_match.group(1)
        api.url.get_file(
            f"https://static.rust-lang.org/dist/{stage0_date}/channel-rust-{stage0_version}.toml",
            "stage0.toml",
            "download corresponding rust manifest",
        )
        return api.toml.read_file(
            "parse commit_hash from manifest",
            "stage0.toml",
        )["pkg"]["rust"]["git_commit_hash"]


def find_already_built_cipd(api: DEPS, revision: str) -> bool:
    with api.step.nest(f"looking for stage0 in CIPD for {revision}"):

        def search_stage0(platform: str, tag_name: str) -> bool:
            results = api.cipd.search(
                package_name=f"fuchsia/third_party/rust/host/{platform}",
                tag=f"{tag_name}:{revision}",
            )
            if results:
                return True
            return False

        for platform in STAGE0_PLATFORMS:
            if not (
                search_stage0(platform, "git_revision")
                or search_stage0(platform, "rust_stage0_toolchain_revision")
            ):
                return False
        return True


# TODO(haowei): make it part of a module.
def find_already_built(
    api: DEPS, revision: str, bucket: str, builders: Iterable[str]
) -> bool:
    with api.step.nest(f"check stage0 is already built for {revision}"):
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
        matched = False
        for b in existing_builds:
            if b.input.gitiles_commit.id == revision:
                if b.status != common_pb2.SUCCESS:
                    return False
                matched = True
        return matched


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def stage0_file_data(
        stage0_rev: str = "main", revision: str = "1dea1", prefix: str = ""
    ) -> recipe_test_api.TestData:
        return api.step_data(
            f"{prefix}read stage0 revision from {stage0_rev}.parse commit_hash from manifest",
            stdout=api.json.output(
                {
                    "pkg": {
                        "rust": {
                            "git_commit_hash": f"{revision}",
                        }
                    }
                }
            ),
        )

    def cipd_search_data(
        os: str,
        arch: str,
        tag_name: str,
        revision: str,
        instances: int,
        prefix: str = "",
    ) -> recipe_test_api.TestData:
        return api.step_data(
            f"{prefix}looking for stage0 in CIPD for {revision}.cipd search fuchsia/third_party/rust/host/{os}-{arch} {tag_name}:{revision}",
            api.cipd.example_search(
                f"fuchsia/third_party/rust/host/{os}-{arch}", instances
            ),
        )

    default_properties = api.properties(
        InputProperties(
            triggers=["rust-stage0-linux-x64"],
        )
    )
    shadow_properties = api.properties(
        InputProperties(
            triggers=["rust-stage0-linux-x64"],
            bucket="toolchain.ci.shadow",
            next_stage_builders_bucket="prod",
            next_stage_builders=[
                "rust-stage0-prod-trigger",
            ],
        )
    )
    yield (
        api.buildbucket_util.test("default")
        + default_properties
        + stage0_file_data("main", "1dea1")
        + stage0_file_data("1dea1", "1dea2")
    )
    yield (
        api.buildbucket_util.test("default_missing_stage0_cipd")
        + default_properties
        + stage0_file_data("main", "1dea1")
        + stage0_file_data("1dea1", "1dea2")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea2",
            instances=0,
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea2",
            instances=0,
        )
    )

    test_build_failure = api.buildbucket.ci_build_message(
        status="FAILURE", builder="rust-stage0-linux-x64"
    )
    mock_failure_schedule_data = api.buildbucket.simulated_schedule_output(
        step_name="trigger stage0 builders with revision 1dea1.buildbucket.run.schedule",
        batch_response=builds_service_pb2.BatchResponse(
            responses=[
                dict(
                    schedule_build=dict(
                        id=test_build_failure.id,
                        builder=dict(builder=test_build_failure.builder.builder),
                    )
                )
            ],
        ),
    )
    mock_failure_collect_data = api.buildbucket.simulated_collect_output(
        step_name="trigger stage0 builders with revision 1dea1.buildbucket.run.collect",
        builds=[test_build_failure],
    )
    yield (
        api.buildbucket_util.test("default_retry")
        + default_properties
        + stage0_file_data("main", "1dea1")
        + stage0_file_data("1dea1", "1dea2")
        + mock_failure_schedule_data
        + mock_failure_collect_data
    )

    def gen_build_message(
        api: TEST_DEPS,
        id_offset: int,
        builder: str,
        revision: str,
        *,
        bucket: str = "toolchain.ci",
        status: str = "SUCCESS",
    ) -> build_pb2.Build:
        return api.buildbucket.ci_build_message(
            build_id=8945511751514863184 + id_offset,
            project="fuchsia",
            bucket=bucket,
            builder=builder,
            revision=revision,
            status=status,
        )

    mock_search_data = api.buildbucket.simulated_multi_predicates_search_results(
        step_name="check stage0 is already built for 1dea1.check scheduled tasks",
        builds=[
            gen_build_message(api, 0, "rust-stage0-linux-x64", "1dea1"),
        ],
    )
    mock_search_data_failed = api.buildbucket.simulated_multi_predicates_search_results(
        step_name="check stage0 is already built for 1dea1.check scheduled tasks",
        builds=[
            gen_build_message(
                api, 0, "rust-stage0-linux-x64", "1dea1", status="FAILURE"
            ),
        ],
    )
    yield (
        api.buildbucket_util.test("default_already_scheduled")
        + default_properties
        + stage0_file_data("main", "1dea1")
        + stage0_file_data("1dea1", "1dea2")
        + mock_search_data
    )
    yield (
        api.buildbucket_util.test("default_already_scheduled_failed")
        + default_properties
        + stage0_file_data("main", "1dea1")
        + stage0_file_data("1dea1", "1dea2")
        + mock_search_data_failed
    )

    yield (
        api.buildbucket_util.test("shadow")
        + shadow_properties
        + stage0_file_data("main", "1dea1")
        + stage0_file_data("1dea1", "1dea2")
    )

    regular_mode_stop_if_in_cipd_properties = api.properties(
        InputProperties(
            triggers=["rust-stage0-linux-x64"],
            triggering_mode=TriggeringMode.REGULAR_MODE_STOP_IF_ALREADY_IN_CIPD,
        )
    )
    yield (
        api.buildbucket_util.test("regular_cipd")
        + regular_mode_stop_if_in_cipd_properties
        + stage0_file_data("main", "1dea1")
        + stage0_file_data("1dea1", "1dea2")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea1",
            instances=0,
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea1",
            instances=0,
        )
    )

    bootstrap_mode_from_file_properties = api.properties(
        InputProperties(
            triggers=["rust-stage0-linux-x64"],
            triggering_mode=TriggeringMode.BOOTSTRAP_MODE_FROM_STAGE0_FILE,
        )
    )
    yield (
        api.buildbucket_util.test("bootstrap_mode_file")
        + bootstrap_mode_from_file_properties
        + stage0_file_data("main", "1dea1")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea1",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea1",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea1", "1dea2", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea1",
            instances=0,
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea1",
            instances=0,
        )
    )

    yield (
        api.buildbucket_util.test("bootstrap_mode_file_failed", status="FAILURE")
        + bootstrap_mode_from_file_properties
        + stage0_file_data("main", "1dea1")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea1",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea1",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea1", "1dea2", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea2",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea2",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea2", "1dea3", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea3",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea3",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea3", "1dea4", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea4",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea4",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea4", "1dea5", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea5",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea5",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea5", "1dea6", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea6",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea6",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea6", "1dea7", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea7",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea7",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea7", "1dea8", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea8",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea8",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea8", "1dea9", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea9",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea9",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea9", "1dea10", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea10",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea10",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea10", "1dea11", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea11",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea11",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea11", "1dea12", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea12",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea12",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea12", "1dea13", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea13",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea13",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea13", "1dea14", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea14",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea14",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea14", "1dea15", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea15",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea15",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea15", "1dea16", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea16",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea16",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea16", "1dea17", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea17",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea17",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea17", "1dea18", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea18",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea18",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea18", "1dea19", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea19",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea19",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea19", "1dea20", prefix="lookup stage0 recursively.")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea20",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea20",
            instances=0,
            prefix="lookup stage0 recursively.",
        )
        + stage0_file_data("1dea20", "1dea21", prefix="lookup stage0 recursively.")
    )

    bootstrap_mode_chain_properties = api.properties(
        InputProperties(
            triggers=["rust-stage0-linux-x64"],
            triggering_mode=TriggeringMode.BOOTSTRAP_MODE_CHAIN,
            bootstrap_chain=[
                "1dea2",
                "1dea3",
            ],
        )
    )
    yield (
        api.buildbucket_util.test("bootstrap_mode_chain")
        + bootstrap_mode_chain_properties
        + stage0_file_data("main", "1dea1")
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea2",
            instances=0,
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea2",
            instances=0,
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="git_revision",
            revision="1dea3",
            instances=0,
        )
        + cipd_search_data(
            "linux",
            "amd64",
            tag_name="rust_stage0_toolchain_revision",
            revision="1dea3",
            instances=0,
        )
    )
