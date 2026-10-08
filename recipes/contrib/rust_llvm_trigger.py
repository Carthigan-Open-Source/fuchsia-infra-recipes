# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for triggering rust LLVM builds."""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlparse

from google.protobuf import timestamp_pb2

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builder_common as builder_common_pb2,
    builds_service as builds_service_pb2,
    common as common_pb2,
)
from PB.recipes.fuchsia.contrib.rust_llvm_trigger import BuildSetMode, InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gitiles as gitiles_module,
    raw_result as raw_result_module,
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


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties
_SECONDS_PER_DAY = 24 * 3600
SHALLOW_DEPTH = 256


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    if not props.start_time_delta_days:
        props.start_time_delta_days = 1
    parsed = urlparse(props.llvm_repo)
    git_host_llvm, git_project_llvm = parsed.hostname, parsed.path.strip("/")
    parsed = urlparse(props.rust_repo)
    git_host_rust, git_project_rust = parsed.hostname, parsed.path.strip("/")
    candidate_commit_llvm = props.llvm_revision
    if not props.llvm_repo:
        gitiles_commit = api.buildbucket.build.input.gitiles_commit
        git_host_llvm = gitiles_commit.host
        git_project_llvm = gitiles_commit.project

    now = int(api.time.time())
    time_range = common_pb2.TimeRange(
        start_time=timestamp_pb2.Timestamp(
            seconds=now - _SECONDS_PER_DAY * props.start_time_delta_days
        ),
        end_time=timestamp_pb2.Timestamp(seconds=now),
    )

    candidate_commit_rust = props.rust_revision
    if not candidate_commit_rust:
        # Query the rust builder build results.
        rust_candidate_commits = api.buildbucket_util.find_common_green_commits_exact(
            bucket=props.input_rust_builder_bucket,
            builders=props.input_rust_builders,
            max_age=datetime.timedelta(days=props.start_time_delta_days),
            n=50,
        )

        if not rust_candidate_commits:
            raise api.step.StepFailure(
                "candidate_commit cannot be found for rust"
            )  # pragma: no cover

        api.step.empty("candidate commits of rust").presentation.logs["stdout"] = (
            "\n".join(rust_candidate_commits)
        )
        candidate_commit_rust = rust_candidate_commits[0]
    elif candidate_commit_rust == "integration":
        candidate_commit_rust = ""
        pkg = api.cipd.describe(
            package_name="fuchsia/third_party/rust/host/linux-amd64",
            version="integration",
            test_data_tags=[
                "git_revisions:" + "a" * 40 + "," + "a" * 40,
            ],
        )
        if not pkg:
            raise api.step.StepFailure(
                "integration ref not found for rust"
            )  # pragma: no cover
        for tag in pkg.tags:
            if tag.tag.startswith("git_revisions:"):
                candidate_commit_rust = tag.tag[
                    len("git_revisions:") : tag.tag.find(",")
                ]
                break
        if not candidate_commit_rust:
            raise api.step.StepFailure(
                "rust revision cannot be retrieved from CIPD integration ref"
            )  # pragma: no cover

    # If not triggered with explicit llvm_revision , query the llvm builder build results.
    if not candidate_commit_llvm:
        repo_url = f"https://{git_host_llvm}/{git_project_llvm}"
        output = api.gitiles.log(
            url=repo_url,
            treeish="refs/heads/main",
            limit=SHALLOW_DEPTH,
            step_name="read commit history",
        )
        commits_history = [entry["id"] for entry in output]
        api.step.empty(f"commit history of {repo_url}").presentation.logs["stdout"] = (
            commits_history
        )
        llvm_candidate_commits = api.buildbucket_util.find_common_green_commits(
            builders=props.input_llvm_builders,
            bucket=props.input_llvm_builder_bucket,
            max_age=datetime.timedelta(days=props.start_time_delta_days),
            commits_history=commits_history,
            n=50,
        )
        if not llvm_candidate_commits:
            raise api.step.StepFailure(
                "candidate_commit cannot be found for llvm"
            )  # pragma: no cover
        api.step.empty("candidate commits of llvm").presentation.logs["stdout"] = (
            "\n".join(llvm_candidate_commits)
        )
        candidate_commit_llvm = llvm_candidate_commits[0]
    elif candidate_commit_llvm == "integration":
        candidate_commit_llvm = ""
        pkg = api.cipd.describe(
            package_name="fuchsia/third_party/clang/linux-amd64",
            version="integration",
            test_data_tags=[
                "git_revision:" + "a" * 40,
            ],
        )
        if not pkg:
            raise api.step.StepFailure(
                "integration ref not found for clang"
            )  # pragma: no cover
        for tag in pkg.tags:
            if tag.tag.startswith("git_revision:"):
                candidate_commit_llvm = tag.tag[len("git_revision:") :]
                break
        if not candidate_commit_llvm:
            raise api.step.StepFailure(
                "integration ref not found for clang"
            )  # pragma: no cover

    prod_builds = api.buildbucket.search_with_multiple_predicates(
        predicate=[
            builds_service_pb2.BuildPredicate(
                builder=builder_common_pb2.BuilderID(
                    project=api.buildbucket.build.builder.project,
                    bucket=props.bucket,
                    builder=builder,
                ),
                create_time=time_range,
                include_experimental=True,
            )
            for builder in props.triggers
        ],
        step_name="check scheduled tasks",
    )
    already_scheduled = False
    for b in prod_builds:
        if (
            b.input.properties["default_ref"] == candidate_commit_rust
            and b.input.properties["llvm_revision"] == candidate_commit_llvm
        ):
            already_scheduled = True
            break
    if already_scheduled:
        api.step.empty(
            f"candidate rust commit{candidate_commit_rust} and llvm commit {candidate_commit_llvm} was already scheduled"
        )
        return
    # Schedule the build.
    api.step.empty(
        f"candidate commit rust:{candidate_commit_rust}, llvm:{candidate_commit_llvm}"
    )

    if props.build_set_mode == BuildSetMode.LLVM:
        triggering_host = git_host_llvm
        triggering_project = git_project_llvm
        triggering_revision = candidate_commit_llvm
    else:
        triggering_host = git_host_rust
        triggering_project = git_project_rust
        triggering_revision = candidate_commit_rust

    gitiles_commit = common_pb2.GitilesCommit(
        host=triggering_host,
        project=triggering_project,
        id=triggering_revision,
        ref="refs/heads/main",
    )

    build_results = api.buildbucket.run(
        schedule_build_requests=[
            api.buildbucket.schedule_request(
                builder,
                bucket=props.bucket,
                gitiles_commit=gitiles_commit,
                swarming_parent_run_id=api.swarming.task_id,
                inherit_buildsets=False,
                properties={
                    "remote": props.rust_repo,
                    "llvm_repository": props.llvm_repo,
                    "llvm_revision": candidate_commit_llvm,
                    "default_ref": candidate_commit_rust,
                },
                tags=[
                    common_pb2.StringPair(
                        key="buildset",
                        value=f"commit/gitiles/{git_host_llvm}/{git_project_llvm}/+/{candidate_commit_llvm}",
                    ),
                    common_pb2.StringPair(
                        key="buildset",
                        value=f"commit/gitiles/{git_host_rust}/{git_project_rust}/+/{candidate_commit_rust}",
                    ),
                ],
            )
            for builder in props.triggers
        ],
        step_name="schedule builds",
        collect_interval=props.interval_secs,
        timeout=props.timeout_secs,
    )

    api.buildbucket_util.display_builds(
        step_name="display builds", builds=build_results, raise_on_failure=True
    )


def gen_rust_llvm_build_message(
    api: TEST_DEPS,
    id_offset: int,
    builder: str,
    llvm_revision: str,
    rust_revision: str,
    *,
    bucket: str = "toolchain.ci",
    status: str = "SUCCESS",
) -> build_pb2.Build:
    ret = api.buildbucket.ci_build_message(
        build_id=8945511751514863184 + id_offset,
        project="fuchsia",
        bucket=bucket,
        builder=builder,
        revision=llvm_revision,
        status=status,
    )
    ret.input.properties.update(
        {
            "llvm_revision": llvm_revision,
            "default_ref": rust_revision,
        }
    )
    return ret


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


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    default_properties = api.properties(
        input_rust_builders=[
            "rust-linux-arm64",
            "rust-linux-x64",
            "rust-mac-x64",
            "rust-windows-x64",
        ],
        input_rust_builder_bucket="toolchain.ci",
        input_llvm_builders=[
            "clang-linux-arm64",
            "clang-linux-x64",
            "clang-mac-x64",
            "clang-windows-x64",
        ],
        input_llvm_builder_bucket="toolchain.ci",
        triggers=["rust-prod-trigger"],
        bucket="prod",
        rust_repo="https://rust.googlesource.com/rust-lang/rust",
        start_time_delta_days=0,
        timeout_secs=3600,
    )
    gitiles_json_test_data = [
        {"id": "6" * 40},
        {"id": "5" * 40},
        {"id": "4" * 40},
        {"id": "3" * 40},
        {"id": "2" * 40},
        {"id": "1" * 40},
    ]

    gitiles_step_data = api.step_data(
        "read commit history", api.json.output(gitiles_json_test_data)
    )
    mock_search_data_rust = (
        api.buildbucket.simulated_search_results(
            step_name="lookup build history.lookup existing builds for rust-linux-x64",
            builds=[
                gen_build_message(api, 0, "rust-linux-x64", "1" * 40),
                gen_build_message(api, 4, "rust-linux-x64", "2" * 40),
            ],
        )
        + api.buildbucket.simulated_search_results(
            step_name="lookup build history.lookup existing builds for rust-mac-x64",
            builds=[
                gen_build_message(api, 1, "rust-mac-x64", "1" * 40),
                gen_build_message(api, 5, "rust-mac-x64", "2" * 40),
            ],
        )
        + api.buildbucket.simulated_search_results(
            step_name="lookup build history.lookup existing builds for rust-windows-x64",
            builds=[
                gen_build_message(api, 2, "rust-windows-x64", "1" * 40),
                gen_build_message(api, 6, "rust-windows-x64", "2" * 40),
            ],
        )
        + api.buildbucket.simulated_search_results(
            step_name="lookup build history.lookup existing builds for rust-linux-arm64",
            builds=[
                gen_build_message(api, 3, "rust-linux-arm64", "1" * 40),
                gen_build_message(api, 7, "rust-linux-arm64", "2" * 40),
            ],
        )
    )

    mock_search_data_llvm = api.buildbucket.simulated_multi_predicates_search_results(
        step_name="lookup build history (2).lookup existing builds",
        builds=[
            gen_build_message(api, 0, "clang-linux-x64", "1" * 40),
            gen_build_message(api, 1, "clang-mac-x64", "2" * 40, status="FAILURE"),
            gen_build_message(api, 2, "clang-windows-x64", "4" * 40),
            gen_build_message(api, 3, "clang-linux-arm64", "5" * 40),
            gen_build_message(api, 4, "clang-linux-x64", "3" * 40),
            gen_build_message(api, 5, "clang-mac-x64", "4" * 40),
            gen_build_message(api, 6, "clang-linux-x64", "5" * 40),
        ],
    )

    mock_search_data_prod = api.buildbucket.simulated_multi_predicates_search_results(
        step_name="check scheduled tasks",
        builds=[
            gen_rust_llvm_build_message(
                api, 7, "rust-prod-trigger", "4" * 40, "1" * 40, bucket="prod"
            )
        ],
    )
    yield (
        api.buildbucket_util.test("default")
        + default_properties
        + gitiles_step_data
        + mock_search_data_rust
        + mock_search_data_llvm
    )

    yield (
        api.buildbucket_util.test("already_scheduled")
        + default_properties
        + gitiles_step_data
        + mock_search_data_rust
        + mock_search_data_llvm
        + mock_search_data_prod
    )

    yield (
        api.buildbucket_util.test("integration_llvm")
        + api.properties(
            input_rust_builders=[
                "rust-linux-arm64",
                "rust-linux-x64",
                "rust-mac-x64",
                "rust-windows-x64",
            ],
            input_rust_builder_bucket="toolchain.ci",
            llvm_revision="integration",
            triggers=["rust-prod-trigger"],
            bucket="prod",
            rust_repo="https://rust.googlesource.com/rust-lang/rust",
            start_time_delta_days=0,
            timeout_secs=3600,
            build_set_mode=BuildSetMode.RUST,
        )
        + mock_search_data_rust
    )

    mock_search_data_llvm_rust_integration = (
        api.buildbucket.simulated_multi_predicates_search_results(
            step_name="lookup build history.lookup existing builds",
            builds=[
                gen_build_message(api, 0, "clang-linux-x64", "1" * 40),
                gen_build_message(api, 1, "clang-mac-x64", "2" * 40, status="FAILURE"),
                gen_build_message(api, 2, "clang-windows-x64", "4" * 40),
                gen_build_message(api, 3, "clang-linux-arm64", "5" * 40),
                gen_build_message(api, 4, "clang-linux-x64", "3" * 40),
                gen_build_message(api, 5, "clang-mac-x64", "4" * 40),
                gen_build_message(api, 6, "clang-linux-x64", "5" * 40),
            ],
        )
    )

    yield (
        api.buildbucket_util.test("integration_rust")
        + api.properties(
            input_llvm_builders=[
                "clang-linux-arm64",
                "clang-linux-x64",
                "clang-mac-x64",
                "clang-windows-x64",
            ],
            input_llvm_builder_bucket="toolchain.ci",
            rust_revision="integration",
            triggers=["rust-prod-trigger"],
            bucket="prod",
            rust_repo="https://rust.googlesource.com/rust-lang/rust",
            start_time_delta_days=0,
            timeout_secs=3600,
            build_set_mode=BuildSetMode.LLVM,
        )
        + gitiles_step_data
        + mock_search_data_llvm_rust_integration
    )
