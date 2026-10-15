# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Bisect build failures without storing state across recipe invocations.

This module implements a stateless bisection algorithm for identifying the
commit that introduced a build failure. It operates by examining recent build
history for a given builder and repository.

Key features and process:
- **Stateless Design**: Each run of the bisector is independent and does not
  rely on stored state from previous bisections. It re-evaluates the situation
  based on current build history.
- **Repository Tracking**: Identifies builders that are configured to track a
  specific code repository.
- **Commit-Based Analysis**: Analyzes builds based on the git commit that
  triggered them, not the time the build executed. This ensures "most recent"
  refers to commit recency.
- **Bisection Logic**:
    1. Finds the "oldest failing" build (triggered by commit F).
    2. Finds the "newest passing" build (triggered by commit P, where P is an
       ancestor of F).
    3. If such a pair (F, P) exists and they are not adjacent in the commit
       history, it triggers a new build for a commit M, which is approximately
       halfway between F and P in the commit history.
- **Build Triggering**: Uses Buildbucket directly to schedule bisection builds.
  This avoids potential build coalescing issues that might occur with
  LUCI Scheduler if multiple triggers (e.g., from a git poller and the
  bisector) happen close together. Bisection builds are tagged to distinguish
  them.
- **Concurrency Control**:
    - Avoids triggering a new build for a commit if a build for that same
      commit is already scheduled or running.
    - Limits the total number of concurrently running/scheduled bisection builds
      globally (across all builders being bisected) to prevent overwhelming the
      CI system. This limit is configurable.
- **Configuration**:
    - `included_buckets`/`excluded_buckets`: Control which Buildbucket buckets
      are considered for bisection.
    - `consoles`: Instead of buckets, you can configure which consoles to
      consider for bisection.
    - `num_builds`: Number of past builds to examine for each builder.
    - `max_age_days`: Maximum age of builds to consider.
    - `dry_run`: If true, identifies bisection candidates but does not trigger
      builds.
- **Interaction with Rerunner**: This recipe is distinct from "rerunner"
  recipes. Rerunners aim to make builders green by retrying flaky failures or
  confirming persistent failures. The bisector, in contrast, assumes a
  persistent failure and aims to attribute it to a specific commit.

Assumptions and Limitations:
- Assumes a linear commit history for the bisection range. Merge commits within
  the range might complicate precise attribution.
- Relies on `do_not_bisect` property in builder configurations to skip
  bisection for specific builders.
- Effectiveness depends on the availability of recent passing and failing
  builds for a given builder. If a builder has been consistently failing for a
  long time, or has no recent passes, bisection cannot start.
- Gitiles queries are used to fetch commit history; quota limits or transient
  Gitiles issues can affect operation.
- If there are too many recent infra failures bisection will not be attempted.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import fnmatch
import json
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from google.protobuf import json_format as jsonpb

from recipe_engine import recipe_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb,
    builds_service as builds_service_pb,
    common as common_pb,
    project_config as bb_pb,
)
from PB.recipe_engine import result as result_pb
from PB.recipe_modules.fuchsia.bisector import properties as properties_pb2
from PB.recipe_modules.fuchsia.bisector.options import Options as BisectorOptions
from PB.recipe_modules.fuchsia.bisector.properties import Commit, InputProperties

if TYPE_CHECKING:
    from . import DEPS

USER_AGENT_KEY = "user_agent"
BISECTOR_USER_AGENT = "bisector"


@dataclasses.dataclass(frozen=True)
class Remote:
    url: str
    branch: str


@dataclasses.dataclass
class Trigger:
    bucket: str
    builder: str
    remote: str
    ref: str
    commit: Commit
    bisector_properties: InputProperties


@dataclasses.dataclass
class ProcessBuilderResult:
    included: bool = False
    triggers: list[Trigger] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class AgeCommit:
    age: int
    commit: Commit

    def vars(self) -> dict:
        return {
            "age": self.age,
            "commit": jsonpb.MessageToDict(self.commit),
        }


class BisectorApi(recipe_api.RecipeApi):
    m: DEPS

    props: InputProperties

    def __init__(
        self, props: properties_pb2.InputProperties, *args: Any, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self._props = props

    @property
    def enabled(self) -> bool:
        return self._props.enabled

    def include_bucket(self, props: BisectorOptions, bucket: str) -> bool:
        if (
            not props.excluded_buckets
            and not props.included_buckets
            and not props.consoles
        ):
            props.included_buckets.append("*.ci")
            props.included_buckets.append("ci")

        for excluded_bucket in props.excluded_buckets:
            if fnmatch.fnmatch(bucket, excluded_bucket):
                return False

        for included_bucket in props.included_buckets:
            if fnmatch.fnmatch(bucket, included_bucket):
                return True

        return False

    def process_builder(
        self,
        bucket_name: str,
        builder: bb_pb.BuilderConfig,
        repos: dict[Remote, tuple[str, ...]],
        attempts: dict[Remote, int],
        max_age_days: int,
        num_builds: int,
        build_output_properties: dict[str, dict[str, Any]],
        failed_builds_threshold: int,
        triggered_builds: Sequence[build_pb.Build],
    ) -> ProcessBuilderResult:
        result = ProcessBuilderResult()

        for build in triggered_builds:
            if (
                build.builder.bucket == bucket_name
                and build.builder.builder == builder.name
            ):
                self.m.step.empty("already has triggered build")
                return result

        if not builder.properties:
            self.m.step.empty("no properties")
            return result

        build_props = json.loads(builder.properties)

        if build_props.get("do_not_bisect"):
            self.m.step.empty("do not bisect")
            return result

        # Don't DoS buildbucket. (And there's no need for this
        # builder to run quickly.)
        self.m.time.sleep(0.5)

        status = self.m.builder_status.retrieve(
            bucket=bucket_name,
            builder=builder.name,
            n=num_builds,
            max_age=datetime.timedelta(days=max_age_days),
        )

        triggers = {}
        for build in status.builds:
            if commit := build.input.gitiles_commit:
                if not commit.ref.startswith("refs/heads/"):
                    continue

                host = commit.host.replace("-review.", ".")

                remote = Remote(
                    f"https://{host}/{commit.project}",
                    commit.ref.removeprefix("refs/heads/"),
                )
                triggers.setdefault(remote, 0)
                triggers[remote] += 1

        maxcount, maxremote = 0, None
        for remote, count in triggers.items():
            pres = self.m.step.empty(f"remote {remote}").presentation
            pres.step_summary_text = f"count {count}"

            if remote and count > maxcount:
                maxcount = count
                maxremote = remote

        if not maxremote:
            pres = self.m.step.empty("no remote").presentation
            pres.step_summary_text = repr(triggers)
            return result

        # If there aren't many triggers from one repository then we have a
        # builder being triggered from multiple repositories or we have
        # something that has been rerun many times by the rerunner and the
        # bisector is unlikely to improve it further. (Bisector-launched builds
        # have triggering commits but rerunner-launched builds do not.)
        if maxcount < len(status.builds) / 4:
            self.m.step.empty("count too low")
            return result

        remote = maxremote
        result.included = True

        # If the builder hasn't recently passed, we don't have a
        # known good commit and can't bisect.
        def is_bisector_build(build: build_pb.Build) -> bool:
            return any(
                tag.key == USER_AGENT_KEY and tag.value == BISECTOR_USER_AGENT
                for tag in build.tags
            )

        # Check for recent passes (excluding bisector builds that might have run
        # on old commits). This ensures that we don't start new bisections when
        # the last non-bisector passing build falls out of the window.
        if not any(
            build.status == common_pb.SUCCESS and not is_bisector_build(build)
            for build in status.builds
        ):
            self.m.step.empty("no recent passes")
            return result

        # If five or more of the recent builds are infra failures,
        # don't trigger more builds.
        infra_failures = [
            x for x in status.builds if x.status == common_pb.INFRA_FAILURE
        ]
        if len(infra_failures) >= 5:
            self.m.step.empty("too many infra failures")
            return result

        with self.m.step.nest(f"cache {remote}") as pres:
            for key in repos.keys():
                self.m.step.empty(str(key))
            pres.step_summary_text = "hit" if remote in repos else "miss"

        if remote not in repos:
            # Avoid hitting gitiles quota. (And there's no need for
            # this builder to run quickly.)
            self.m.time.sleep(10.0)

            def gitiles_log() -> list[dict[str, Any]]:
                with self.m.time.timeout(30):
                    return self.m.gitiles.log(
                        url=remote.url,
                        treeish=remote.branch,
                        limit=200,
                        test_data=[
                            {"id": self.test_api.commit40(x)} for x in range(200)
                        ],
                    )

            # If the gitiles query fails it's likely a quota issue. Wait
            # two minutes and try again. Only retry once since this could
            # be a permissions issue.
            try:
                log = gitiles_log()
            except self.m.step.StepFailure:  # pragma: no cover
                # After failing to retrieve this repository a few times, stop
                # adding the delay. It's not likely to help anything.
                attempts.setdefault(remote, 0)
                attempts[remote] += 1
                if attempts[remote] < 5:
                    self.m.time.sleep(2 * 60.0)
                log = gitiles_log()

            repos[remote] = [
                Commit(
                    hash=x["id"],
                    author=x.get("author", {}).get("email", "author@example.com"),
                    first_line=x.get(
                        "message",
                        "unspecified-commit-message",
                    ).split("\n")[0],
                )
                for x in log
            ]

        statuses: dict[str, list[common_pb.Status]] = {}
        for build in status.builds:
            if build.status & common_pb.ENDED_MASK and build.input.gitiles_commit:
                commit = build.input.gitiles_commit.id
                statuses.setdefault(commit, [])
                statuses[commit].append(build.status)

        passes = {
            commit for commit, status in statuses.items() if common_pb.SUCCESS in status
        }
        failures = {
            commit for commit, status in statuses.items() if common_pb.FAILURE in status
        }

        oldest_failure: AgeCommit | None = None
        newest_passing: AgeCommit | None = None
        num_failed_builds = 0
        for i, commit in enumerate(repos[remote]):
            if commit.hash in passes:
                newest_passing = AgeCommit(i, commit)
                break
            if commit.hash in failures:
                num_failed_builds += 1
                if num_failed_builds >= failed_builds_threshold:
                    oldest_failure = AgeCommit(i, commit)

        if oldest_failure is None or newest_passing is None:
            pres = self.m.step.empty("no need to bisect").presentation
            pres.step_summary_text = repr(
                dict(
                    oldest_failure=oldest_failure.vars() if oldest_failure else None,
                    newest_passing=newest_passing.vars() if newest_passing else None,
                )
            )
            return result

        build_props = {
            "newest_passing": newest_passing.vars() if newest_passing else None,
            "oldest_failure": oldest_failure.vars() if oldest_failure else None,
            "attributed": False,
            "scheduling": False,
            "remote": remote.url,
            "branch": remote.branch,
        }
        build_output_properties.setdefault(bucket_name, {})
        build_output_properties[bucket_name][builder.name] = build_props

        self.m.step.empty("newest passing").presentation.step_summary_text = repr(
            newest_passing,
        )
        self.m.step.empty("oldest failing").presentation.step_summary_text = repr(
            oldest_failure,
        )

        picked = oldest_failure.age + (newest_passing.age - oldest_failure.age) // 2
        if picked in (newest_passing.age, oldest_failure.age):
            self.m.step.empty("already attributed")
            build_props["attributed"] = True
            pres = self.m.step.empty("props").presentation
            pres.properties["builders"] = build_output_properties
            return result

        def commit_link(commit: Commit) -> dict[str, str]:
            key = (
                f"{commit.hash[0:7]} {commit.author.split('@')[0]} {commit.first_line}"
            )
            value = f"{remote.url}/+/{commit.hash}"
            return {key: value}

        with self.m.step.nest("picked") as pres:
            commit = repos[remote][picked]
            self.m.step.empty(str(picked))
            pres.links.update(commit_link(commit))
            build_props["picked"] = AgeCommit(picked, commit).vars()

        failing_blamelist = [
            repos[remote][i] for i in range(newest_passing.age - 1, picked - 1, -1)
        ]
        pres = self.m.step.empty("failing blamelist").presentation
        pres.step_summary_text = (
            "If this bisector-triggered build fails, then one of the commits below is "
            "likely responsible for the original failure."
        )
        for blame in failing_blamelist:
            pres.links.update(commit_link(blame))

        passing_blamelist = [
            repos[remote][i] for i in range(picked - 1, oldest_failure.age - 1, -1)
        ]
        pres = self.m.step.empty("passing blamelist").presentation
        pres.step_summary_text = (
            "If this bisector-triggered build passes, then one of the commits below is "
            "likely responsible for the original failure."
        )
        for blame in passing_blamelist:
            pres.links.update(commit_link(blame))

        module_props = properties_pb2.InputProperties(
            enabled=True,
            remote=remote.url,
            branch=remote.branch,
            commit=commit.hash,
            failing_blamelist=failing_blamelist,
            passing_blamelist=passing_blamelist,
        )

        build_props["already_scheduled"] = False
        for build in status.builds:
            if (
                build.status
                in (
                    common_pb.SCHEDULED,
                    common_pb.STARTED,
                )
                and build.input.gitiles_commit
                and build.input.gitiles_commit.id == commit.hash
            ):
                self.m.step.empty("already scheduled")
                build_props["already_scheduled"] = True
                pres = self.m.step.empty("props").presentation
                pres.properties["builders"] = build_output_properties
                return result

        self.m.step.empty("scheduling")
        result.triggers.append(
            Trigger(
                bucket=bucket_name,
                builder=builder.name,
                remote=remote.url,
                ref=remote.branch,
                commit=commit,
                bisector_properties=module_props,
            )
        )
        build_props["scheduling"] = True
        pres = self.m.step.empty("props").presentation
        pres.properties["builders"] = build_output_properties

        return result

    def get_builder_groups_by_consoles(
        self,
        consoles: list[str],
        bb_cfg: bb_pb.BuildbucketCfg,
    ) -> dict[str, list[tuple[str, bb_pb.BuilderConfig]]]:
        builder_groups = {}
        consoles_by_bucket_and_builder = {}

        def get_bucket_builder_from_console_builder(
            builder_name: str,
        ) -> tuple[str, str]:
            # The builder name from the milo config is in the format:
            # buildbucket/luci.{project}.{bucket}/{builder}.
            parts = builder_name.split("/", 2)
            return parts[1].split(".", 2)[2], parts[2]

        milo_cfg = self.m.luci_config.milo()
        for console_name in consoles:
            matches = [c for c in milo_cfg.consoles if c.id == console_name]
            assert matches, f"no console with name {console_name!r}"
            console = matches[0]
            for builder in console.builders:
                bucket, builder_name = get_bucket_builder_from_console_builder(
                    builder.name
                )
                consoles_by_builder = consoles_by_bucket_and_builder.get(bucket, {})
                if builder_name not in consoles_by_builder.keys():
                    consoles_by_builder[builder_name] = []
                consoles_by_builder[builder_name].append(console_name)
                consoles_by_bucket_and_builder[bucket] = consoles_by_builder
            builder_groups[console_name] = []

        for bucket in bb_cfg.buckets:
            consoles_by_builder = consoles_by_bucket_and_builder.get(bucket.name, {})
            if consoles_by_builder:
                for builder in bucket.swarming.builders:
                    for console_group in consoles_by_builder.get(builder.name, []):
                        builder_groups[console_group].append((bucket.name, builder))
        return builder_groups

    def get_builder_groups_by_buckets(
        self,
        opts: BisectorOptions,
        bb_cfg: bb_pb.BuildbucketCfg,
    ) -> dict[str, list[tuple[str, bb_pb.BuilderConfig]]]:
        builder_groups = {}
        excluding = False
        with contextlib.ExitStack() as stack:
            for bucket in bb_cfg.buckets:
                if not self.include_bucket(opts, bucket.name):
                    if bucket.swarming.builders:
                        if not excluding:
                            excluding = True
                            stack.enter_context(self.m.step.nest("excluding"))

                        with self.m.step.nest(bucket.name):
                            self.m.step.empty(
                                f"{len(bucket.swarming.builders)} builders",
                            )

                else:
                    builder_groups[bucket.name] = [
                        (bucket.name, builder) for builder in bucket.swarming.builders
                    ]

        return builder_groups

    def __call__(self, opts: BisectorOptions) -> result_pb.RawResult:
        assert not (
            opts.consoles and (opts.included_buckets or opts.excluded_buckets)
        ), "must choose to bisect by consoles or buckets, not both"
        opts.dry_run = opts.dry_run or self.m.buildbucket_util.is_dev_or_try
        opts.max_age_days = opts.max_age_days or 7
        opts.num_builds = opts.num_builds or 15

        # The 999999999 value is not meant to be a limit that's actually
        # reached, it's just there to remove the need to check if
        # opts.max_triggered_builds is zero.
        opts.max_triggered_builds = opts.max_triggered_builds or 999999999

        state = self.m.builder_state.fetch_previous_state()
        state.setdefault("triggered_builds", [])
        builds = self.m.buildbucket.get_multi(state["triggered_builds"])
        for bbid, build in builds.items():
            if build.status & common_pb.ENDED_MASK:
                state["triggered_builds"].remove(bbid)
        self.m.builder_state.save(state)

        if len(state["triggered_builds"]) >= opts.max_triggered_builds:
            summary = (
                f"Already running {len(state['triggered_builds'])} bisection builds."
            )

            pres = self.m.step.empty("max triggered builds").presentation
            pres.step_summary_text = summary

            return result_pb.RawResult(
                summary_markdown=summary,
                status=common_pb.SUCCESS,
            )

        bb_cfg: bb_pb.BuildbucketCfg = self.m.luci_config.buildbucket()

        builds_to_launch: list[tuple[str, str]] = []

        repos: dict[Remote, tuple[str, ...]] = {}
        attempts: dict[Remote, int] = {}

        build_output_properties = {}

        # builder_groups is a dict that maps the group name (bucket if bisecting
        # by bucket or console name if bisecting by console) to a list of tuples
        # that describe the bucket and builder config of the builders included
        # in that group.
        if opts.consoles:
            builder_groups = self.get_builder_groups_by_consoles(opts.consoles, bb_cfg)
        else:
            builder_groups = self.get_builder_groups_by_buckets(opts, bb_cfg)

        with self.m.defer.context() as defer:
            for builder_group, builders in builder_groups.items():
                with self.m.step.nest(builder_group) as pres:
                    included = excluded = 0
                    for bucket_name, builder in builders:
                        step_name = (
                            f"{bucket_name}/{builder.name}"
                            if opts.consoles
                            else builder.name
                        )
                        with self.m.step.nest(step_name) as builder_pres:
                            builder_pres.links[step_name] = (
                                self.m.buildbucket.builder_url(
                                    bucket=bucket_name,
                                    builder=builder.name,
                                )
                            )
                            deferred_result = defer(
                                self.process_builder,
                                bucket_name=bucket_name,
                                builder=builder,
                                repos=repos,
                                attempts=attempts,
                                max_age_days=opts.max_age_days,
                                num_builds=opts.num_builds,
                                build_output_properties=build_output_properties,
                                failed_builds_threshold=opts.failed_builds_threshold,
                                triggered_builds=list(builds.values()),
                            )
                            if deferred_result.is_ok():
                                result = deferred_result.result()
                                if result.included:
                                    included += 1
                                else:
                                    excluded += 1
                                builds_to_launch.extend(result.triggers)

                    pres.step_summary_text = f"included {included}, excluded {excluded}"

                    # These don't help users much but are useful for testing.
                    self.m.step.empty(f"included {included}")
                    self.m.step.empty(f"excluded {excluded}")

            if not builds_to_launch:
                self.m.step("nothing to launch", None)
                return result_pb.RawResult(
                    summary_markdown="nothing to launch",
                    status=common_pb.SUCCESS,
                )

            bb_requests: list[builds_service_pb.ScheduleBuildRequest] = []

            for trigger in builds_to_launch:
                host = self.m.gerrit.host_from_remote_url(trigger.remote)
                host = host.replace("-review.", ".")

                bb_requests.append(
                    self.m.buildbucket.schedule_request(
                        bucket=trigger.bucket,
                        builder=trigger.builder,
                        gitiles_commit=common_pb.GitilesCommit(
                            host=host,
                            project=self.m.gerrit.project_from_remote_url(
                                trigger.remote,
                            ),
                            id=trigger.commit.hash,
                            ref=f"refs/heads/{trigger.ref}",
                        ),
                        properties={
                            "$fuchsia/bisector": jsonpb.MessageToDict(
                                trigger.bisector_properties,
                                preserving_proto_field_name=True,
                            ),
                        },
                        tags=[
                            common_pb.StringPair(
                                key=USER_AGENT_KEY,
                                value=BISECTOR_USER_AGENT,
                            ),
                        ],
                    ),
                )

            # Shuffle requests so if we're close to max_triggered_builds all
            # requests have a chance to be scheduled, not just those that come
            # from alphabetically earlier bucket/builder names.
            self.m.random.shuffle(bb_requests)

            def bb_request_sort_key(
                req: builds_service_pb.ScheduleBuildRequest,
            ) -> tuple[str, str]:
                return (req.builder.bucket, req.builder.builder)

            num_existing_builds = len(state["triggered_builds"])
            if num_existing_builds + len(bb_requests) > opts.max_triggered_builds:
                orig_len = len(bb_requests)
                truncated = bb_requests[
                    opts.max_triggered_builds - num_existing_builds :
                ]
                del bb_requests[opts.max_triggered_builds - num_existing_builds :]
                pres = self.m.step.empty(
                    f"truncated {orig_len - len(bb_requests)} requests"
                ).presentation
                pres.step_summary_text = (
                    f"max_triggered_builds = {opts.max_triggered_builds}"
                )
                for req in sorted(truncated, key=bb_request_sort_key):
                    name = f"{req.builder.bucket}/{req.builder.builder}"
                    pres.links[name] = (
                        f"https://ci.chromium.org/ui/p/{req.builder.project}/"
                        f"builders/{name}"
                    )

            if opts.dry_run:
                with self.m.step.nest("dry-run, not launching builds"):
                    self.m.step.empty(f"{len(bb_requests)} requests")

                    links: list[tuple[str, str]] = []

                    for req in sorted(bb_requests, key=bb_request_sort_key):
                        bucket_builder: str = (
                            f"{req.builder.bucket}/{req.builder.builder}"
                        )
                        pres = self.m.step.empty(bucket_builder).presentation
                        builder_link = (
                            "https://ci.chromium.org/ui/p/"
                            f"{req.builder.project}/builders/{bucket_builder}"
                        )
                        pres.links["builder"] = builder_link
                        links.append((bucket_builder, builder_link))

                        commit = req.gitiles_commit
                        pres.links["commit"] = (
                            f"https://{commit.host}/{commit.project}/+/{commit.id}"
                        )

                links_combined: str = "".join(
                    f"<br/>[{name}]({link})" for name, link in links
                )

                return result_pb.RawResult(
                    summary_markdown=(
                        f"dry-run, would have launched: {links_combined}"
                    ),
                    status=common_pb.SUCCESS,
                )

            with self.m.step.nest("launch") as pres:
                self.m.step.empty(f"{len(bb_requests)} requests")

                links: list[tuple[str, str]] = []

                if bb_requests:
                    deferred_result = defer(
                        self.m.buildbucket.schedule,
                        bb_requests,
                        include_sub_invs=False,
                    )
                    if deferred_result.is_ok():
                        builds: list[build_pb.Build] = deferred_result.result()
                        for build in builds:
                            bucket_builder: str = (
                                f"{build.builder.bucket}/{build.builder.builder}"
                            )
                            link: str = self.m.buildbucket.build_url(
                                build_id=build.id,
                            )
                            pres.links[bucket_builder] = link
                            links.append((bucket_builder, link))
                            state["triggered_builds"].append(build.id)

                        self.m.builder_state.save(state)

                links_combined: str = "".join(
                    f"<br/>[{name}]({link})" for name, link in links
                )

                return result_pb.RawResult(
                    summary_markdown=f"launched: {links_combined}",
                    status=common_pb.SUCCESS,
                )

    def summary(
        self,
        message: str,
        status: common_pb.Status = common_pb.SUCCESS,
    ) -> str:
        """Add bisector info to the given message.

        This is intended to be called prior to passing an error message into a
        build's summary_markdown. If the current build was launched by the
        bisector, the summary_markdown will then have an extra paragraph added
        indicating that it was launched by the bisector.

        This helps people understand the ordering of builds on builder pages;
        the ordering is by build start time, which people normally assume
        (correctly) to be correspond to commit timestamp ordering. But the build
        ordering differs from commit timestamp ordering when bisector builds are
        launched on older commits, so adding some info to the summary is useful
        to tell people that those builds are out of commit order.
        """
        assert isinstance(message, str), f"wrong type: {type(message)}"
        if not self.enabled:
            return message

        result: list[str] = []

        launched_by_bisector = (
            "**This build was launched by the bisector on an older commit.**"
        )

        if message:
            if launched_by_bisector in message:
                return message
            result.append(message)
            result.append("")

        result.append(launched_by_bisector)

        def format_commit(commit: Commit) -> str:
            return (
                f"[{commit.hash[0:7]}]({self._props.remote}/+/{commit.hash}) "
                f"{commit.author.split('@')[0]} {commit.first_line}"
            )

        result.append("")
        attributed: bool | None = None
        if status == common_pb.SUCCESS:
            if len(self._props.passing_blamelist) == 1:
                result.append(
                    "The commit responsible for the original failure appears to be:"
                )
                attributed = True
            elif len(self._props.passing_blamelist) > 1:
                result.append(
                    "The commit responsible for the original failure is likely among:"
                )
                attributed = False
            for blame in self._props.passing_blamelist:
                result.append(f"* {format_commit(blame)}")

        else:
            if len(self._props.failing_blamelist) == 1:
                result.append(
                    "The commit responsible for the original failure appears to be:"
                )
                attributed = True
            elif len(self._props.failing_blamelist) > 1:
                result.append(
                    "The commit responsible for the original failure is likely among:"
                )
                attributed = False
            for blame in self._props.failing_blamelist:
                result.append(f"* {format_commit(blame)}")

        if attributed is True:
            result.append("")
            result.append("Bisection is complete.")

        elif attributed is False:
            result.append("")
            result.append(
                "Bisection will continue unless the builder starts passing on its own."
            )

        return "\n".join(result)
