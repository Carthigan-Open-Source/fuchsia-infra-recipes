# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import dataclasses
import datetime
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from google.protobuf import duration_pb2

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builder_common as builder_common_pb2,
    builds_service as builds_service_pb2,
    common as common_pb2,
)

from RECIPE_MODULES.fuchsia.utils import pluralize

if TYPE_CHECKING:
    from . import DEPS, TEST_API

# As of 2021-10-19, the `api.buildbucket.collect()` timeout defaults to
# something too short. We never want subbuild collection to timeout; we'd rather
# the whole build time out.
COLLECT_TIMEOUT = datetime.timedelta(hours=24)

# Regex to match fully-qualified GCE zone codes (e.g. "us-central1-a", "us-west1-b")
# and ignore general geographic Swarming prefix dimensions (e.g. "us", "us-central").
# Every GCP zone name is structured in three hyphen-separated parts:
# - Geography (e.g. us, europe, asia)
# - Region (e.g. central1, west4)
# - Zone Letter (e.g. a, b, c)
_GCE_ZONE_PATTERN = re.compile(r"^[a-z]+-[a-z0-9]+-[a-z]$")

# We implicitly rely on a select few properties being passed through
# from the parent build to the subbuild.
# NOTE: Only dynamically computed properties should be passed through
# automatically. Any static properties (i.e. properties that don't change
# between builds) should be configured explicitly on the subbuild's builder
# rather than implicitly passing them through.
PASS_THROUGH_PROPERTIES = {
    # Used to signal to child builds that they were launched by a bisector.
    "$fuchsia/bisector",
    # Used by toolchain recipes to pass commit info.
    "$fuchsia/checkout",
    # recipe_wrapper may pass some properties to subbuilds via this field.
    "$fuchsia/recipe_wrapper",
    # If a parent build is running under recipe testing, then the
    # subbuild is as well, and it should be made aware of that.
    "$fuchsia/recipe_testing",
    # Needed for subbuilds to determine how the parent was invoked in CV
    # (e.g. whether it's a dry run or full run).
    "$recipe_engine/cq",
    "$recipe_engine/cv",
    # Set by recipe_wrapper. A subbuild should inherit the same integration base
    # revision as its parent so the two builds use the same version of recipes
    # and properties.
    "integration_base_revision",
    # Set by `led edit-recipe-bundle -property-only` to point to the uploaded
    # recipe bundle. It's then up to recipe_wrapper to download the recipe
    # bundle and execute it. A led subbuild should use the same recipe bundle
    # version as its parent.
    "led_cas_recipe_bundle",
    # Normally set in the builder properties. If using led to provide this property,
    # this should be inherited by the subbuild.
    "recipe_integration_remote",
    # Only set when using led to test a build at a specific manifest revision.
    "base_manifest_revision",
}


@dataclasses.dataclass
class SubbuildResult:
    """Subbuild result metadata."""

    builder: str
    build_id: str
    url: str | None = None
    build_proto: build_pb2.Build | None = None
    bot_died_pre_bbagent: bool = False

    def __post_init__(self) -> None:
        self.build_id = str(self.build_id)


class SubbuildApi(recipe_api.RecipeApi):
    """API for launching subbuilds and collecting the results."""

    m: DEPS
    test_api: TEST_API

    SubbuildResult = SubbuildResult

    def launch(
        self,
        builder_names: Sequence[str],
        presentation: recipe_api.StepPresentation,
        extra_properties: Mapping[str, Any] | None = None,
        set_swarming_parent_run_id: bool = True,
        hide_in_gerrit: bool = True,
        include_sub_invs: bool = True,
        experiments: Sequence[str] | None = None,
        can_outlive_parent: bool | None = None,
        as_shadow_if_parent_is_led: bool = True,
        gerrit_changes: Sequence[common_pb2.GerritChange] | None = None,
        gitiles_commit: common_pb2.GitilesCommit | None = None,
    ) -> dict[str, SubbuildResult]:
        """Launches builds with buildbucket or led.

        If the current task was launched with led, then subbuilds will also be
        launched with led.

        Args:
          builder_names (list(str)): The names of the builders to launch.
          presentation (StepPresentation): The presentation to add logs to.
          extra_properties (dict): The extra set of properties to launch the
            builders with. These will override the parent properties that will be
            passed to the children by default.
          set_swarming_parent_run_id (bool): Whether to set swarming parent run
            ID on buildbucket builds.
          hide_in_gerrit (bool): Hide buildbucket subbuilds in the Gerrit UI.
          include_sub_invs (bool): Whether the parent should inherit ResultDB
            test results from the child builds.
          can_outlive_parent (bool|None): Whether the child build should be allowed to
            outlive the parent. Passed through to buildbucket.schedule_request().
          as_shadow_if_parent_is_led (bool): Whether to launch the subbuild in the
            shadow bucket if parent is led. This should be set to False if it is desired
            to trigger a non-shadow build from a led-launched build.

        Returns:
          launched_builds (dict): The launched_builds is a map from builder name
          to the corresponding SubbuildResult.
        """
        parent_properties = self.m.properties.thaw()
        properties = {
            key: val
            for key, val in parent_properties.items()
            if key and key in PASS_THROUGH_PROPERTIES
        }
        if extra_properties:
            properties.update(extra_properties)

        reqs = []
        swarming_parent_run_id = (
            self.m.swarming.task_id if set_swarming_parent_run_id else None
        )
        bb_tags = {"skip-retry-in-gerrit": "subbuild"}
        if hide_in_gerrit:
            bb_tags["hide-in-gerrit"] = "subbuild"
        enabled_experiments = {}
        if experiments:
            for exp in experiments:
                enabled_experiments[exp] = True
        req_gerrit_changes = (
            self.m.buildbucket.INHERIT if gerrit_changes is None else gerrit_changes
        )
        req_gitiles_commit = (
            self.m.buildbucket.INHERIT if gitiles_commit is None else gitiles_commit
        )
        build_id = int(self.m.buildbucket.build.id or 0)
        build_number = int(self.m.buildbucket.build.number or 0)
        fallback_seq = build_number or (build_id >> 20)
        checked_regions: dict[str, bool] = {}
        regions_quota_info: dict[str, Any] = {}
        for i, builder_name in enumerate(builder_names):
            builder = self.split_builder(builder_name)
            dimensions = None
            req_properties = dict(properties)
            if req_properties.get("use_shared_cache"):
                candidate_zones = []
                cores = None
                compiler_size = None
                builder_dims = {}
                try:
                    builder_dims = self.get_builder_dimensions(builder)
                    cores = builder_dims.get("cores")
                    compiler_size = builder_dims.get("compiler_size")
                except self.m.step.StepFailure:
                    pass

                if self.m.buildbucket_util.is_tryjob:
                    cache_key = req_properties.get("cache_key")
                    try:
                        candidate_zones = (
                            self.m.gce_disk_manager.get_valid_snapshot_zones(
                                f"get valid snapshot zones for {builder.builder}",
                                builder.builder,
                                cache_key=cache_key,
                            )
                        )
                    except self.m.step.StepFailure:
                        candidate_zones = []
                elif self.m.buildbucket_util.is_ci:
                    try:
                        pool = builder_dims.get("pool")
                        candidate_zones = self.get_ci_zones(
                            pool=pool, cores=cores, compiler_size=compiler_size
                        )
                    except self.m.step.StepFailure:
                        candidate_zones = []

                quota_healthy_zones = []
                for zone in candidate_zones or []:
                    region = "-".join(zone.split("-")[:-1])
                    if region not in checked_regions:
                        is_healthy, q_info = self.check_region_ssd_quota(region)
                        checked_regions[region] = is_healthy
                        regions_quota_info[region] = q_info
                    if checked_regions[region]:
                        quota_healthy_zones.append(zone)

                if quota_healthy_zones:
                    quota_healthy_zones = sorted(quota_healthy_zones)
                    prev_zone = None
                    if len(quota_healthy_zones) > 1 and self.m.buildbucket_util.is_ci:
                        try:
                            prev_builds = self.m.buildbucket.search(
                                builds_service_pb2.BuildPredicate(builder=builder),
                                limit=5,
                                fields=self.m.buildbucket.DEFAULT_FIELDS,
                                timeout=15,
                                step_name=(f"get previous build for {builder.builder}"),
                            )
                            for prev_b in prev_builds:
                                if (
                                    prev_b.input
                                    and "shared_cache_zone" in prev_b.input.properties
                                ):
                                    raw_zone = prev_b.input.properties[
                                        "shared_cache_zone"
                                    ]
                                    assert isinstance(raw_zone, str)
                                    prev_zone = raw_zone
                                    break
                        except (self.m.step.StepFailure, Exception):
                            pass

                    if prev_zone:
                        if prev_zone in quota_healthy_zones:
                            prev_idx = quota_healthy_zones.index(prev_zone)
                            primary_zone = quota_healthy_zones[
                                (prev_idx + 1) % len(quota_healthy_zones)
                            ]
                        else:
                            next_zones = [
                                z for z in quota_healthy_zones if z > prev_zone
                            ]
                            primary_zone = (
                                next_zones[0] if next_zones else quota_healthy_zones[0]
                            )
                    else:
                        primary_zone = quota_healthy_zones[
                            (fallback_seq + i) % len(quota_healthy_zones)
                        ]
                    req_properties["shared_cache_zone"] = primary_zone
                    dimensions = self._build_zone_dimensions(
                        primary_zone=primary_zone,
                        valid_zones=quota_healthy_zones,
                        cores=cores,
                        compiler_size=compiler_size,
                    )
                else:
                    req_properties["use_shared_cache"] = False
            reqs.append(
                self.m.buildbucket.schedule_request(
                    project=builder.project,
                    bucket=builder.bucket,
                    builder=builder.builder,
                    properties=req_properties,
                    dimensions=dimensions,
                    swarming_parent_run_id=swarming_parent_run_id,
                    priority=(
                        self.m.buildbucket.INHERIT
                        if self.m.led.launched_by_led
                        else None
                    ),  # Leave unset to avoid overriding priority from configs
                    # unless we are triggering a build from led which defaults to
                    # priority 255. In this case, use the priority of the parent.
                    tags=self.m.buildbucket.tags(**bb_tags),
                    experiments=enabled_experiments,
                    can_outlive_parent=can_outlive_parent,
                    as_shadow_if_parent_is_led=as_shadow_if_parent_is_led,
                    led_inherit_parent=True,
                    gerrit_changes=req_gerrit_changes,
                    gitiles_commit=req_gitiles_commit,
                )
            )

        if regions_quota_info:
            presentation.properties["shared_cache_quota_checked"] = regions_quota_info

        scheduled_builds = self.m.buildbucket.schedule(
            reqs, step_name="schedule", include_sub_invs=include_sub_invs
        )

        builds = {}
        for build in scheduled_builds:
            build_url = f"https://ci.chromium.org/b/{build.id}"
            builds[build.builder.builder] = SubbuildResult(
                builder=build.builder.builder, build_id=str(build.id), url=build_url
            )
            presentation.links[build.builder.builder] = build_url

        return builds

    def split_builder(self, builder_name: str) -> builder_common_pb2.BuilderID:
        """Split a builder name into parts, filling in from current build."""
        parent = self.m.buildbucket.build.builder

        *prefixes, name = builder_name.split("/")
        assert len(prefixes) <= 2, f"bad builder_name {builder_name}"
        if len(prefixes) == 2:
            project, bucket = prefixes
        elif len(prefixes) == 1:
            project = parent.project
            bucket = prefixes[0]
        else:
            project = parent.project
            bucket = self.m.buildbucket.shadowed_bucket or parent.bucket

        return builder_common_pb2.BuilderID(
            project=project, bucket=bucket, builder=name
        )

    def check_region_ssd_quota(
        self, region: str, min_quota_gb: int = 40000
    ) -> tuple[bool, dict[str, Any]]:
        """Checks if a GCP region has sufficient SSD quota available."""
        bucket = self.m.buildbucket.build.builder.bucket or ""
        gcp_project = "fuchsia-infra-dev" if "dev" in bucket else "fuchsia-infra"

        step_result = self.m.gcloud(
            "compute",
            "regions",
            "describe",
            region,
            f"--project={gcp_project}",
            "--format=json",
            step_name=f"check SSD quota for {region}",
            stdout=self.m.raw_io.output_text(add_output_log=True),
            infra_step=True,
            ok_ret="any",
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.raw_io.test_api
            ).stream_output_text(
                '{"quotas": [{"metric": "SSD_TOTAL_GB", "limit": 100000.0, "usage": 50000.0}]}'
            ),
        )
        quota_info: dict[str, Any] = {
            "limit_gb": 0.0,
            "usage_gb": 0.0,
            "available_gb": 0.0,
            "quota_healthy": False,
        }
        if step_result.retcode != 0 or not step_result.stdout:
            step_result.presentation.step_text = (
                "Failed to query quota (assuming insufficient)"
            )
            return False, quota_info

        try:
            quota_data = self.m.json.loads(step_result.stdout)
        except ValueError:
            step_result.presentation.step_text = (
                "Invalid JSON from quota query (assuming insufficient)"
            )
            return False, quota_info

        for quota in quota_data.get("quotas", []):
            if quota.get("metric") == "SSD_TOTAL_GB":
                limit = float(quota.get("limit") or 0.0)
                usage = float(quota.get("usage") or 0.0)
                available = limit - usage
                is_healthy = available >= min_quota_gb
                quota_info.update(
                    {
                        "limit_gb": limit,
                        "usage_gb": usage,
                        "available_gb": available,
                        "quota_healthy": is_healthy,
                    }
                )
                step_result.presentation.step_text = f"Available SSD: {available:.0f} GB (limit: {limit:.0f} GB, usage: {usage:.0f} GB)"
                return is_healthy, quota_info

        step_result.presentation.step_text = "SSD_TOTAL_GB quota metric not found"
        return False, quota_info

    def get_builder_dimensions(
        self, builder_id: builder_common_pb2.BuilderID
    ) -> dict[str, str]:
        """Queries Buildbucket Builders.GetBuilder RPC via prpc to retrieve configured dimensions."""
        request_data = {
            "id": {
                "project": builder_id.project,
                "bucket": builder_id.bucket,
                "builder": builder_id.builder,
            }
        }
        step_result = self.m.step(
            f"get builder dimensions for {builder_id.builder}",
            [
                "prpc",
                "call",
                self.m.buildbucket.host,
                "buildbucket.v2.Builders.GetBuilder",
            ],
            stdin=self.m.json.input(request_data),
            stdout=self.m.json.output(add_json_log="on_failure"),
            infra_step=True,
            timeout=30,
            step_test_data=lambda: cast(
                recipe_test_api.RecipeTestApi, self.m.json.test_api
            ).output_stream(
                {
                    "config": {
                        "dimensions": [
                            "cores:32",
                            "pool:luci.fuchsia.ci",
                        ],
                    }
                }
            ),
        )

        output = step_result.stdout or {}
        config = output.get("config", {})
        dimensions = {}
        for dim_str in config.get("dimensions", []):
            if ":" in dim_str:
                k, v = dim_str.split(":", 1)
                dimensions[k] = v

        if not dimensions:
            raise self.m.step.InfraFailure(
                f"Failed to retrieve builder dimensions for {builder_id.builder}"
            )

        step_text_parts = []
        if "compiler_size" in dimensions:
            step_text_parts.append(f"compiler_size={dimensions['compiler_size']}")
        step_text_parts.append(f"cores={dimensions.get('cores', 'unset')}")
        step_text_parts.append(f"pool={dimensions.get('pool', 'unset')}")
        self.m.step.active_result.presentation.step_text = ", ".join(step_text_parts)
        return dimensions

    def get_ci_zones(
        self,
        pool: str | None = None,
        cores: str | None = None,
        compiler_size: str | None = None,
    ) -> list[str]:
        """Queries Swarming for active zones matching the specified pool and compiler size or core count."""
        if not pool:
            raise self.m.step.InfraFailure(
                "Pool dimension is required to query active zones"
            )
        if not compiler_size and not cores:
            raise self.m.step.InfraFailure(
                "Cores or compiler_size dimension is required to query active zones"
            )

        allowed_zones = self.m.gce_disk_manager.default_snapshot_zones

        if compiler_size:
            queries = [
                (
                    f"query live zones for {pool} (compiler_size={s.strip()})",
                    {"pool": pool, "compiler_size": s.strip()},
                )
                for s in str(compiler_size).split("|")
                if s.strip()
            ]
        else:
            queries = [
                (
                    f"query live zones for {pool} ({c.strip()} cores)",
                    {"pool": pool, "cores": c.strip()},
                )
                for c in str(cores).split("|")
                if c.strip()
            ]

        zones = set()
        for step_name, query_dims in queries:
            bots = self.m.swarming.list_bots(
                step_name=step_name,
                dimensions=query_dims,
                fields=["items(dimensions)"],
            )

            for bot in bots:
                if bot.is_dead or bot.quarantined or not bot.dimensions:
                    continue
                for zone in bot.dimensions.get("zone", []):
                    if _GCE_ZONE_PATTERN.match(zone) and (
                        not allowed_zones or zone in allowed_zones
                    ):
                        zones.add(zone)

        result = sorted(zones)
        if not result:
            dim_desc = (
                f"compiler_size '{compiler_size}'"
                if compiler_size
                else f"{cores} cores"
            )
            raise self.m.step.InfraFailure(
                f"No active Swarming bots found in pool '{pool}' with {dim_desc}"
            )

        self.m.step.active_result.presentation.step_text = (
            f"Live zones: {', '.join(result)}"
        )
        self.m.step.active_result.presentation.logs["zones"] = result
        return result

    def _build_zone_dimensions(
        self,
        primary_zone: str,
        valid_zones: list[str],
        cores: str | None = None,
        compiler_size: str | None = None,
    ) -> list[common_pb2.RequestedDimension]:
        """Constructs RequestedDimension entries for zone fallback.

        Swarming enforces a hard limit of at most 8 dimension combinations per
        task slice. To avoid exceeding this limit when multi-core dimensions (e.g.
        'cores:32|44') or multi-zone fallbacks are used, the secondary fallback
        tier is capped at floor(8 / num_options).
        """
        fallback_zones = [primary_zone]
        if len(valid_zones) > 1:
            # Swarming allows at most 8 dimension combinations per task slice.
            # If neither compiler_size nor cores is known, assume at least 2 options
            # (e.g. '32|44') to defensively avoid exceeding the limit.
            if compiler_size:
                num_options = len(
                    [s for s in str(compiler_size).split("|") if s.strip()]
                )
            elif cores:
                num_options = len([c for c in str(cores).split("|") if c.strip()])
            else:
                num_options = 2
            max_zones = max(1, 8 // max(1, num_options))
            sorted_zones = sorted(valid_zones)
            if primary_zone in sorted_zones:
                idx = sorted_zones.index(primary_zone)
                sorted_zones = sorted_zones[idx:] + sorted_zones[:idx]
            fallback_zones = sorted(sorted_zones[:max_zones])

        if self.m.buildbucket_util.is_tryjob:
            # On tryjobs, skip the 60s single-zone primary_zone slice so the 60s
            # Swarming sticky-cache slice can match warm bots across any valid
            # snapshot zone, and cold fallbacks use the 120s multi-zone slice.
            return [
                common_pb2.RequestedDimension(
                    key="zone",
                    value="|".join(fallback_zones),
                    expiration=duration_pb2.Duration(seconds=120),
                )
            ]

        dimensions = [
            common_pb2.RequestedDimension(
                key="zone",
                value=primary_zone,
                expiration=duration_pb2.Duration(seconds=60),
            )
        ]
        if len(fallback_zones) > 1:
            dimensions.append(
                common_pb2.RequestedDimension(
                    key="zone",
                    value="|".join(fallback_zones),
                    expiration=duration_pb2.Duration(seconds=120),
                )
            )
        return dimensions

    def collect(
        self,
        build_ids: Sequence[str],
        extra_fields: frozenset[str] = frozenset(),
        eager: bool = False,
    ) -> collections.OrderedDict[str, SubbuildResult]:
        """Collects builds with the provided build_ids.

        Args:
          build_ids (list(str)): The list of build ids to collect results for.
          presentation (StepPresentation): The presentation to add logs to.
          extra_fields (set): Extra fields to include in the buildbucket
            response.
          eager (bool): Passed through to builbucket.collect_builds().

        Returns:
          A map from build IDs to the corresponding SubbuildResult.
        """
        bb_fields = self.m.buildbucket.DEFAULT_FIELDS.union({"summary_markdown"}).union(
            extra_fields
        )

        builds = self.m.buildbucket.collect_builds(
            [int(build_id) for build_id in build_ids],
            interval=20,  # Lower from default of 60 b/c we're impatient.
            timeout=int(COLLECT_TIMEOUT.total_seconds()),
            step_name="collect",
            fields=bb_fields,
            eager=eager,
        )

        failed_build_tasks_ids = [
            task_id
            for b in builds.values()
            if (
                b.status != common_pb2.SUCCESS
                and b.status & common_pb2.ENDED_MASK
                # Filter out unset task IDs, which may occur if Buildbucket
                # failed to create a swarming task for the build for some
                # reason.
                and (task_id := self.m.buildbucket.backend_task_id_from_build(b))
            )
        ]
        if failed_build_tasks_ids:
            # Wait for the underlying Swarming tasks to complete. The Swarming
            # task for a Buildbucket build can take significantly longer to
            # complete than the build itself due to post-processing outside the
            # scope of the build's recipe (e.g. cache pruning). If the parent
            # build and its Swarming task both complete before the subbuild's
            # Swarming task finishes post-processing, then the subbuild's
            # Swarming task will be killed by Swarming due to the parent being
            # complete.
            #
            # That is actually working as intended. However, it's confusing for
            # a subbuild to be marked as killed when the recipe actually exited
            # normally; "killed" usually only happens for CV builds, when a
            # build is canceled by CV because a new patchset of the triggering
            # CL is uploaded. So it's convenient to have dashboards and queries
            # ignore "killed" tasks. We use this workaround to ensure that
            # failed subbuilds with long post-processing steps have time to
            # complete and exit cleanly with a plain old "COMPLETED (FAILURE)"
            # status.
            #
            # We only do this if the subbuild failed as a latency optimization.
            # If all subbuilds passed, the parent will go on to do some more
            # steps using the results of the subbuilds, leaving time for the
            # subbuilds' tasks to complete asynchronously, so we don't want to
            # block here while the tasks complete.
            self.m.swarming.collect(
                f"wait for {pluralize('task', failed_build_tasks_ids)} to complete",
                failed_build_tasks_ids,
            )
        subbuilds = {}
        for build in builds.values():
            if not (build.status & common_pb2.ENDED_MASK):
                continue
            is_pre_bbagent_bot_died = (
                build.status == common_pb2.INFRA_FAILURE
                and "Task bot died" in build.summary_markdown
                and not build.HasField("start_time")
            )
            if is_pre_bbagent_bot_died:
                build.summary_markdown = f"{build.summary_markdown.strip()} (before bbagent started; 0 steps executed)"
            subbuilds[str(build.id)] = SubbuildResult(
                builder=build.builder.builder,
                build_id=str(build.id),
                build_proto=build,
                bot_died_pre_bbagent=is_pre_bbagent_bot_died,
            )
        return collections.OrderedDict(
            sorted(subbuilds.items(), key=lambda item: (item[1].builder, item[0]))
        )

    def get_property(self, build_proto: build_pb2.Build, property_name: str) -> Any:
        """Retrieve an output property from a subbuild's Build proto.

        Ensures a clear and unified missing property error message across all
        builders that use this recipe module.
        """
        try:
            return build_proto.output.properties[property_name]
        except ValueError:
            raise self.m.step.InfraFailure(
                f"Subbuild did not set the {property_name!r} output property"
            )
