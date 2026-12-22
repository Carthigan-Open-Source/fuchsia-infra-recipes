# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builder_common as builder_common_pb2,
    builds_service as builds_service_pb2,
    common as common_pb2,
)

from RECIPE_MODULES.fuchsia import buildbucket_util as buildbucket_util_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    properties: properties_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS) -> None:
    api.buildbucket_util.log_input_properties()

    builds = api.buildbucket.collect_builds(
        build_ids=[
            123456789012345678,
            987654321098765432,
            112233445566778899,
            199887766554433221,
        ]
    )
    _, build = builds.popitem()
    api.buildbucket_util.last_build(
        status=common_pb2.FAILURE,
        tags=[("key1", "value1"), ("key2", "value2")],
        max_age=datetime.timedelta(days=2),
    )

    api.buildbucket_util.build_status(api.step.StepFailure("step failed"))

    api.buildbucket_util.build_status(api.step.InfraFailure("infra step failed"))

    api.buildbucket_util.build_status(Exception("recipe crash"))

    api.buildbucket_util.full_builder_name(
        builder_common_pb2.BuilderID(
            project=build.builder.project,
            bucket=f"{build.builder.bucket}.shadow",
            builder=build.builder.builder,
        ),
    )

    api.buildbucket_util.full_builder_name(
        builder_common_pb2.BuilderID(
            project=build.builder.project,
            bucket=f"{build.builder.bucket}.shadow",
            builder=build.builder.builder,
        ),
        remove_shadow=True,
    )

    # Truncation should happen here due to overlarge raw text and small max line
    # length.
    api.buildbucket_util.summary_message(
        "INFO: useful information\n" * 1000,
        "(message truncated)",
        max_line_length=5,
    )
    # No truncation should happen here.
    api.buildbucket_util.summary_message(
        "INFO: useful information\n" * 10,
        "(message truncated)",
    )

    # Truncation should happen here, but the split must not be in the middle of
    # a unicode char's bytes or else the string will no longer be valid utf-8
    # and passing it into a Build proto's summary_markdown field will fail.
    char = "→"
    char_byte_count = len(char.encode("utf-8"))
    original_summary = char * 10
    truncation_message = "(message truncated)"
    truncated_summary = api.buildbucket_util.summary_message(
        original_summary, truncation_message, max_line_length=(5 * char_byte_count) - 1
    )
    assert truncated_summary == f"````\n{char * 3}...\n````\n\n{truncation_message}", (
        truncated_summary
    )
    api.step.empty("summary", step_text=truncated_summary)

    # Allow pointless statements for testing.
    # ruff: noqa: B018
    api.buildbucket_util.triggering_branch
    api.buildbucket_util.is_dev_environment
    api.buildbucket_util.is_dev_or_try
    api.buildbucket_util.is_shadowed
    api.buildbucket_util.is_tryjob
    api.buildbucket_util.is_ci
    api.buildbucket_util.bucket

    commits = api.buildbucket_util.find_common_green_commits_exact(
        bucket="toolchain.ci",
        builders=[
            "clang-linux-arm64",
            "clang-linux-x64",
            "clang-mac-x64",
            "clang-windows-x64",
        ],
    )
    log = "\n".join(commits)
    step_result = api.step.empty("find_common_green_commit_exact results")
    step_result.presentation.logs["stdout"] = log

    commits = api.buildbucket_util.find_common_green_commits(
        bucket="toolchain.ci",
        builders=[
            "clang-linux-arm64",
            "clang-linux-x64",
            "clang-mac-x64",
            "clang-windows-x64",
        ],
        commits_history=[
            "6" * 40,
            "5" * 40,
            "4" * 40,
            "3" * 40,
            "2" * 40,
            "1" * 40,
        ],
    )
    log = "\n".join(commits)
    step_result = api.step.empty("find_common_green_commit results")
    step_result.presentation.logs["stdout"] = log

    if api.properties.get("test_tryjob_helpers"):
        # Test trigger_tryjobs
        build_ids = api.buildbucket_util.trigger_tryjobs(
            step_name="trigger tryjobs",
            builders=["fuchsia/try/fuchsia-coverage"],
            gerrit_change=common_pb2.GerritChange(
                host="fuchsia-review.googlesource.com",
                project="fuchsia",
                change=123456,
                patchset=3,
            ),
        )
        assert build_ids == ["123456789"], build_ids

        # Test trigger_tryjobs with BuilderID
        build_ids = api.buildbucket_util.trigger_tryjobs(
            step_name="trigger tryjobs with builder id",
            builders=[
                builder_common_pb2.BuilderID(
                    project="fuchsia",
                    bucket="try",
                    builder="fuchsia-coverage",
                )
            ],
        )
        assert build_ids == ["123456789"], build_ids

        # Test trigger_tryjobs with empty builders
        build_ids = api.buildbucket_util.trigger_tryjobs(
            step_name="trigger tryjobs empty",
            builders=[],
        )
        assert build_ids == [], build_ids

        # Test trigger_tryjobs with invalid builder string
        try:
            api.buildbucket_util.trigger_tryjobs(
                step_name="trigger tryjobs invalid",
                builders=["invalid_builder_string"],
            )
        except ValueError:
            pass

        # Test collect_tryjobs
        api.buildbucket_util.collect_tryjobs(
            step_name="collect tryjobs success",
            build_ids=["123456789"],
        )

        api.buildbucket_util.collect_tryjobs(
            step_name="collect tryjobs failure",
            build_ids=["987654321"],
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
    mock_search_data = api.buildbucket.simulated_multi_predicates_search_results(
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

    yield (
        api.buildbucket_util.test("basic_tryjob", tryjob=True)
        + api.buildbucket.simulated_search_results([api.buildbucket.ci_build_message()])
        + api.buildbucket_util.tryjob_branch("some-branch")
    )

    yield (
        api.buildbucket_util.test("led_job")
        + api.properties(
            **{"$recipe_engine/led": {"led_run_id": "led/user_example.com/abc123"}}
        )
    )

    yield (
        api.buildbucket_util.test("led_real_build", generic=True, bucket="ci")
        + api.properties(**{"$recipe_engine/led": {"shadowed_bucket": "shade"}})
    )

    yield api.buildbucket_util.test("green_build") + mock_search_data

    yield api.buildbucket_util.test("exact_match") + mock_search_data_exact

    yield api.test("empty_build_input")

    yield (
        api.buildbucket_util.test("test_tryjob_helpers", status="FAILURE")
        + api.properties(test_tryjob_helpers=True)
        + api.buildbucket.simulated_schedule_output(
            builds_service_pb2.BatchResponse(
                responses=[
                    dict(
                        schedule_build=api.buildbucket.try_build_message(
                            project="fuchsia",
                            bucket="try",
                            builder="fuchsia-coverage",
                            build_id=123456789,
                        )
                    )
                ]
            ),
            step_name="trigger tryjobs.schedule",
        )
        + api.buildbucket.simulated_schedule_output(
            builds_service_pb2.BatchResponse(
                responses=[
                    dict(
                        schedule_build=api.buildbucket.try_build_message(
                            project="fuchsia",
                            bucket="try",
                            builder="fuchsia-coverage",
                            build_id=123456789,
                        )
                    )
                ]
            ),
            step_name="trigger tryjobs with builder id.schedule",
        )
        + api.buildbucket.simulated_collect_output(
            [
                api.buildbucket.try_build_message(
                    project="fuchsia",
                    bucket="try",
                    builder="fuchsia-coverage",
                    build_id=123456789,
                    status="SUCCESS",
                )
            ],
            step_name="collect tryjobs success.collect",
        )
        + api.buildbucket.simulated_collect_output(
            [
                api.buildbucket.try_build_message(
                    project="fuchsia",
                    bucket="try",
                    builder="fuchsia-coverage",
                    build_id=987654321,
                    status="FAILURE",
                ),
            ],
            step_name="collect tryjobs failure.collect",
        )
    )
