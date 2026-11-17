# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for triggering clang prod builds."""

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
from PB.recipes.fuchsia.contrib.clang_trigger import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gitiles as gitiles_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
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
MAX_NUMBER_OF_BUILD = 30


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    if not props.start_time_delta_days:
        props.start_time_delta_days = 1
    # Read commit history.
    if api.buildbucket.build.input.gitiles_commit.id:
        gitiles_commit = api.buildbucket.build.input.gitiles_commit
        git_host = gitiles_commit.host
        git_project = gitiles_commit.project
        git_ref = gitiles_commit.ref
        git_treeish = gitiles_commit.id
    else:  # pragma: no cover
        parsed = urlparse(props.repo or props.remote)
        git_host = parsed.hostname
        git_project = parsed.path.strip("/")
        git_ref = props.ref or "refs/heads/main"
        git_treeish = props.revision or git_ref
    repo_url = f"https://{git_host}/{git_project}"
    output = api.gitiles.log(
        url=repo_url,
        treeish=git_treeish,
        limit=256,
        step_name="read commit history",
    )
    commits_history = [entry["id"] for entry in output]
    api.step.empty(f"commit history of {repo_url}").presentation.logs["stdout"] = (
        commits_history
    )
    # Query the build results.
    now = int(api.time.time())
    time_range = common_pb2.TimeRange(
        start_time=timestamp_pb2.Timestamp(
            seconds=now - _SECONDS_PER_DAY * props.start_time_delta_days
        ),
        end_time=timestamp_pb2.Timestamp(seconds=now),
    )
    if props.exact_match:
        candidate_commits = api.buildbucket_util.find_common_green_commits_exact(
            builders=props.input_builders,
            bucket=props.input_builder_bucket,
            max_age=datetime.timedelta(days=props.start_time_delta_days),
            n=MAX_NUMBER_OF_BUILD,
        )
    else:
        candidate_commits = api.buildbucket_util.find_common_green_commits(
            builders=props.input_builders,
            bucket=props.input_builder_bucket,
            max_age=datetime.timedelta(days=props.start_time_delta_days),
            commits_history=commits_history,
            n=MAX_NUMBER_OF_BUILD,
        )
    if not candidate_commits:
        raise api.step.StepFailure(
            "candidate_commit cannot be found"
        )  # pragma: no cover
    api.step.empty("candidate commits to trigger").presentation.logs["stdout"] = (
        candidate_commits
    )
    candidate_commit = candidate_commits[0]
    # TODO(haowei): Change it to the trigger builder once this change
    # lands.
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
    builders_to_trigger = props.triggers
    already_scheduled = False
    if not props.retrigger_on_failures:
        already_scheduled = candidate_commit in {
            b.input.gitiles_commit.id for b in prod_builds
        }
    else:
        builders_status_map = {}
        for builder in props.triggers:
            builders_status_map[builder] = False

        for b in prod_builds:
            if (
                b.builder.builder in builders_status_map
                and candidate_commit == b.input.gitiles_commit.id
                and b.status == common_pb2.Status.SUCCESS
            ):
                builders_status_map[b.builder.builder] = True
        builders_to_trigger = [
            b for b, scheduled in builders_status_map.items() if not scheduled
        ]
        if not builders_to_trigger:
            already_scheduled = True

    if already_scheduled:
        api.step.empty(f"candidate commit {candidate_commit} was already scheduled")
        return
    # Schedule the build.
    api.step.empty(f"candidate commit {candidate_commit}")
    # Trigger prod builders.
    # TODO(haowei): Consider inherit fields except "id" from
    # parent after verifying the pipeline works.
    gitiles_commit = common_pb2.GitilesCommit(
        host=git_host,
        project=git_project,
        id=candidate_commit,
        ref=git_ref,
    )

    build_results = api.buildbucket.run(
        schedule_build_requests=[
            api.buildbucket.schedule_request(
                builder,
                bucket=props.bucket,
                gitiles_commit=gitiles_commit,
                swarming_parent_run_id=api.swarming.task_id,
                inherit_buildsets=False,
                tags=[
                    common_pb2.StringPair(
                        key="buildset",
                        value=f"commit/gitiles/{git_host}/{git_project}/+/{candidate_commit}",
                    ),
                ],
            )
            for builder in builders_to_trigger
        ],
        step_name="schedule builds",
        collect_interval=props.interval_secs,
        timeout=props.timeout_secs,
    )

    api.buildbucket_util.display_builds(
        step_name="display builds", builds=build_results, raise_on_failure=True
    )


def gen_build_message(
    api: TEST_DEPS,
    id_offset: int,
    builder: str,
    revision: str,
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
        InputProperties(
            input_builders=[
                "clang-linux-arm64",
                "clang-linux-x64",
                "clang-mac-x64",
                "clang-windows-x64",
            ],
            input_builder_bucket="toolchain.ci",
            triggers=["clang-prod-trigger"],
            bucket="prod",
            timeout_secs=3600,
        )
    )
    retrigger_on_failures_properties = api.properties(
        InputProperties(
            input_builders=[
                "clang-linux-arm64",
                "clang-linux-x64",
                "clang-mac-x64",
                "clang-windows-x64",
            ],
            input_builder_bucket="toolchain.ci",
            triggers=["clang-prod-trigger"],
            bucket="prod",
            timeout_secs=3600,
            retrigger_on_failures=True,
        )
    )
    exact_match_properties = api.properties(
        InputProperties(
            input_builders=[
                "clang-linux-arm64",
                "clang-linux-x64",
                "clang-mac-x64",
                "clang-windows-x64",
            ],
            exact_match=True,
            start_time_delta_days=30,
            input_builder_bucket="toolchain.ci",
            triggers=["clang-prod-trigger"],
            bucket="prod",
            timeout_secs=3600,
        )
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
    mock_search_data = api.buildbucket.simulated_multi_predicates_search_results(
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

    mock_search_data_exact = (
        api.buildbucket.simulated_search_results(
            step_name="lookup build history.lookup existing builds for clang-linux-x64",
            builds=[
                gen_build_message(api, 0, "clang-linux-x64", "1" * 40),
                gen_build_message(api, 4, "clang-linux-x64", "2" * 40),
            ],
        )
        + api.buildbucket.simulated_search_results(
            step_name="lookup build history.lookup existing builds for clang-mac-x64",
            builds=[
                gen_build_message(api, 1, "clang-mac-x64", "1" * 40),
                gen_build_message(api, 5, "clang-mac-x64", "2" * 40),
            ],
        )
        + api.buildbucket.simulated_search_results(
            step_name="lookup build history.lookup existing builds for clang-windows-x64",
            builds=[
                gen_build_message(api, 2, "clang-windows-x64", "1" * 40),
                gen_build_message(api, 6, "clang-windows-x64", "2" * 40),
            ],
        )
        + api.buildbucket.simulated_search_results(
            step_name="lookup build history.lookup existing builds for clang-linux-arm64",
            builds=[
                gen_build_message(api, 3, "clang-linux-arm64", "1" * 40),
                gen_build_message(api, 7, "clang-linux-arm64", "2" * 40),
            ],
        )
    )

    mock_search_data_prod = api.buildbucket.simulated_multi_predicates_search_results(
        step_name="check scheduled tasks",
        builds=[
            gen_build_message(
                api, 7, "clang-prod-trigger", "4" * 40, bucket="prod", status="SUCCESS"
            )
        ],
    )

    mock_search_data_prod_failure = (
        api.buildbucket.simulated_multi_predicates_search_results(
            step_name="check scheduled tasks",
            builds=[
                gen_build_message(
                    api,
                    7,
                    "clang-prod-trigger",
                    "4" * 40,
                    bucket="prod",
                    status="FAILURE",
                )
            ],
        )
    )

    yield (
        api.buildbucket_util.test("default")
        + default_properties
        + gitiles_step_data
        + mock_search_data
    )

    yield (
        api.buildbucket_util.test("exact_match")
        + exact_match_properties
        + gitiles_step_data
        + mock_search_data_exact
    )

    yield (
        api.buildbucket_util.test("already_scheduled")
        + retrigger_on_failures_properties
        + gitiles_step_data
        + mock_search_data
        + mock_search_data_prod
    )

    yield (
        api.buildbucket_util.test("already_scheduled_with_failures")
        + retrigger_on_failures_properties
        + gitiles_step_data
        + mock_search_data
        + mock_search_data_prod_failure
    )
