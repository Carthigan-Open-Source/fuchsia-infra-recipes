# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import Any

from recipe_engine import recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builds_service as builds_service_pb2,
)


class SubbuildTestApi(recipe_test_api.RecipeTestApi):
    def ci_build_message(
        self,
        builder: str,
        input_props: dict | None = None,
        output_props: dict | None = None,
        **kwargs: Any,
    ) -> build_pb2.Build:
        """Generates a CI Buildbucket Build message.

        Args:
          builder (str): The builder name.
          input_props (Dict): Input properties to set on the build.
          output_props (Dict): Output properties to set on the build.
          kwargs: Forwarded to BuildbucketApi.ci_build_message.

        See BuildBucketTestApi.ci_build_message for full parameter documentation.
        """
        project = kwargs.pop("project", "fuchsia")
        msg = self.m.buildbucket.ci_build_message(
            builder=builder, project=project, **kwargs
        )
        msg.infra.backend.task.id.id = "abc123"
        msg.input.properties.update(input_props if input_props else {})
        msg.output.properties.update(output_props if output_props else {})
        return msg

    def try_build_message(
        self,
        builder: str,
        input_props: dict | None = None,
        output_props: dict | None = None,
        **kwargs: Any,
    ) -> build_pb2.Build:
        """Generates a try Buildbucket Build message.

        Args:
          builder (str): The builder name.
          input_props (Dict): Input properties to set on the build.
          output_props (Dict): Output properties to set on the build.
          kwargs: Forwarded to BuildbucketApi.try_build_message.

        See BuildBucketTestApi.try_build_message for full parameter documentation.
        """
        project = kwargs.pop("project", "fuchsia")
        msg = self.m.buildbucket.try_build_message(
            builder=builder, project=project, **kwargs
        )
        msg.infra.backend.task.id.id = "abc123"
        msg.input.properties.update(input_props if input_props else {})
        msg.output.properties.update(output_props if output_props else {})
        return msg

    def child_build_steps(
        self,
        builds: list[build_pb2.Build],
        launch_step: str = "build",
        collect_step: str = "build",
        collect_attempt: int = 1,
        step_name_prefix: str = "",
    ) -> recipe_test_api.TestData:
        """Generates step data to schedule and collect from child builds.

        Args:
          builds (list(build_pb2.Build)): The builds to schedule and collect from.
        """
        responses = []
        for build in builds:
            responses.append(
                dict(schedule_build=dict(id=build.id, builder=build.builder))
            )
        mock_schedule_data = self.m.buildbucket.simulated_schedule_output(
            step_name=step_name_prefix + f"{launch_step}.schedule",
            batch_response=builds_service_pb2.BatchResponse(responses=responses),
        )

        index = "" if collect_attempt <= 1 else (f" ({collect_attempt})")
        mock_collect_data = self.m.buildbucket.simulated_collect_output(
            step_name=step_name_prefix + f"{collect_step}.collect{index}",
            builds=builds,
        )
        return mock_schedule_data + mock_collect_data

    def mock_live_ci_zones(
        self,
        pool: str = "luci.fuchsia.ci",
        cores: str | None = "32",
        compiler_size: str | None = None,
        zones: tuple[str, ...] = ("us-central1-a", "us-central1-b", "us-central1-c"),
        launch_step: str = "build",
        step_name_prefix: str = "",
        count: int = 1,
    ) -> recipe_test_api.TestData:
        """Generates step test data for query live zones step."""
        if compiler_size:
            queries = [
                (
                    f"query live zones for {pool} (compiler_size={s})",
                    "compiler_size",
                    s,
                )
                for s in str(compiler_size).split("|")
            ]
        else:
            queries = [
                (
                    f"query live zones for {pool} ({c} cores)",
                    "cores",
                    c,
                )
                for c in str(cores).split("|")
            ]
        ret = recipe_test_api.TestData()
        for query_desc, dim_key, dim_val in queries:
            bot_list = [
                {
                    "bot_id": f"bot-{z}",
                    "dimensions": [
                        {"key": "pool", "value": [pool]},
                        {"key": dim_key, "value": [dim_val]},
                        {"key": "zone", "value": [z, "us", "us-central"]},
                    ],
                }
                for z in zones
            ]
            for idx in range(1, count + 1):
                suffix = "" if idx == 1 else f" ({idx})"
                step = step_name_prefix + f"{launch_step}.{query_desc}{suffix}"
                ret += self.step_data(step, self.m.json.output(bot_list))
        return ret

    def mock_previous_builds(
        self,
        builder: str,
        builds: list[build_pb2.Build],
        launch_step: str = "build",
        step_name_prefix: str = "",
    ) -> recipe_test_api.TestData:
        """Generates step data to mock previous builds search for a builder."""
        step = step_name_prefix + f"{launch_step}.get previous build for {builder}"
        return self.m.buildbucket.simulated_search_results(builds, step)

    def mock_previous_build(
        self,
        builder: str,
        shared_cache_zone: str | None = "us-central1-a",
        build_id: int = 123456789,
        launch_step: str = "build",
        step_name_prefix: str = "",
    ) -> recipe_test_api.TestData:
        """Generates step data to mock previous build search for a builder."""
        input_props = (
            {"shared_cache_zone": shared_cache_zone} if shared_cache_zone else {}
        )
        msg = self.ci_build_message(
            builder=builder,
            build_id=build_id,
            input_props=input_props,
        )
        return self.mock_previous_builds(
            builder=builder,
            builds=[msg],
            launch_step=launch_step,
            step_name_prefix=step_name_prefix,
        )
