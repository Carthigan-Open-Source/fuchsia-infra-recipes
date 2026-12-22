# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import datetime
import functools
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence, Set
from typing import TYPE_CHECKING, Any, cast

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

DEFAULT_SEARCH_TIMEOUT = datetime.timedelta(minutes=5)


class BuildbucketUtilApi(recipe_api.RecipeApi):
    """Module for high-level buildbucket utilities specific to Fuchsia infra."""

    m: DEPS
    test_api: TEST_API

    # The maximum number of bytes allowed in a Buildbucket build's summary
    # markdown.
    MAX_SUMMARY_SIZE = 4000

    DEFAULT_SEARCH_TIMEOUT = DEFAULT_SEARCH_TIMEOUT

    @property
    def bucket(self) -> str:
        if self.m.led.shadowed_bucket:
            return self.m.led.shadowed_bucket
        return self.m.buildbucket.build.builder.bucket

    @property
    def is_dev_environment(self) -> bool:
        """Whether the current build is running in dev environment."""
        bucket_name = self.m.buildbucket.build.builder.bucket
        return "dev" in bucket_name.split(".")

    @property
    def is_shadowed(self) -> bool:
        """Whether the current builder is in a shadow bucket."""
        bucket_name = self.m.buildbucket.build.builder.bucket
        return "shadow" in bucket_name.split(".")

    @property
    def is_tryjob(self) -> bool:
        """Whether the current build is running as a tryjob."""
        bucket_name = self.m.buildbucket.build.builder.bucket
        return "try" in bucket_name.split(".")

    @property
    def is_ci(self) -> bool:
        """Whether the current build is running as a CI build."""
        bucket_name = self.m.buildbucket.build.builder.bucket
        return "ci" in bucket_name.split(".")

    @property
    def is_dev_or_try(self) -> bool:
        """Whether the current build is running as a tryjob or in dev environments."""
        return self.is_dev_environment or self.is_tryjob

    @functools.cached_property
    def triggering_ref(self) -> str | None:
        """Determine the git ref that triggered this build.

        - If this is a tryjob, returns the target branch for the triggering CL,
          e.g. "refs/heads/main".
        - If this is a CI build, returns the ref of the commit that triggered
          the build, e.g. "refs/heads/main" or
          "refs/tags/releases/6.20211025.2.1".
        - If the build input is empty, returns None.
        """
        with self.m.step.nest("resolve triggering ref") as presentation:
            bb_input = self.m.buildbucket.build.input
            if bb_input.gerrit_changes:
                change = bb_input.gerrit_changes[0]
                branch = self.m.gerrit.change_details(
                    name="get change details",
                    change_id=f"{change.project}~{change.change}",
                    host=change.host,
                    test_data=cast(
                        recipe_test_api.RecipeTestApi, self.m.json.test_api
                    ).output({"branch": "main"}),
                ).json.output["branch"]
                ref = f"refs/heads/{branch}"
            elif bb_input.gitiles_commit.ref:
                ref = bb_input.gitiles_commit.ref
            else:
                ref = None

            if ref:
                presentation.step_text = ref

            return ref

    @property
    def triggering_branch(self) -> str | None:
        """Return the name of the git branch that triggered this build.

        Returns None if the build has no build input, or if it is a CI build
        triggered by a non-branch ref, e.g. a tag.
        """
        ref = self.triggering_ref
        branch_prefix = "refs/heads/"
        if ref and ref.startswith(branch_prefix):
            return ref.removeprefix(branch_prefix)
        return None

    def log_input_properties(self, step_name: str = "input properties") -> None:
        """Create a step with the build's input properties attached as a log.

        This is helpful to run as a first step for recipes that are always run
        using recipe_wrapper. Because the properties are read from a git repo at
        runtime rather than passed via normal builder input properties, they
        will not be visible in the normal place in the build results page, so as
        a workaround we show them under a dedicated step.

        The properties also get logged under the top-level "stderr" build log,
        so it's not absolutely necessary to call this function in order for the
        properties to be visible, but it can be useful for frequently-used
        recipes where people with limited infra knowledge may sometimes want to
        see the input properties.
        """
        with self.m.step.nest(step_name) as presentation:
            properties = collections.OrderedDict(
                sorted(
                    self.m.properties.thaw().items(),
                    # Sort recipe module properties last, since they're
                    # generally less interesting than top-level properties.
                    key=lambda item: (item[0].startswith("$"), item[0]),
                )
            )
            # Present input properties for easy debugging.
            # TODO(olivernewman): This will become unnecessary if and when
            # Buildbucket lets a build update its own properties, assuming those
            # updates propagate to the build results page.
            presentation.logs["properties"] = self.m.json.dumps(
                properties, indent=2, sort_keys=False
            )

    def full_builder_name(
        self,
        builder: builder_common_pb2.BuilderID | None = None,
        remove_shadow: bool = False,
    ) -> str:
        """Retrieve the full name of the current builder.

        Args:
            builder (BuilderID proto): proto to use in place of
                self.m.buildbucket.build.builder
            remove_shadow (bool): Whether to remove "shadow" from bucket names
                (e.g., "foo.ci.shadow" to "foo.ci")
        """
        builder = builder or self.m.buildbucket.build.builder
        bucket = builder.bucket
        if remove_shadow:
            bucket = ".".join(part for part in bucket.split(".") if part != "shadow")
        return f"{builder.project}/{bucket}/{builder.builder}"

    def build_status(self, exc: BaseException) -> common_pb2.Status:
        """Get corresponding build status for an exception."""
        if isinstance(exc, self.m.step.InfraFailure):
            return common_pb2.INFRA_FAILURE
        if isinstance(exc, self.m.step.StepFailure):
            return common_pb2.FAILURE
        return common_pb2.INFRA_FAILURE

    def last_n_builds(
        self,
        project: str | None = None,
        bucket: str | None = None,
        builder: str | None = None,
        fields: Iterable[str] | None = None,
        status: common_pb2.Status | None = None,
        tags: Sequence[tuple[str, str]] = (),
        max_age: datetime.timedelta | None = None,
        n: int = 1,
        timeout: datetime.timedelta | int | float = DEFAULT_SEARCH_TIMEOUT,
    ) -> list[build_pb2.Build]:
        """Returns the build protos for a builder's most recent builds.

        Args:
          project: LUCI project. If None, defaults to current build's project.
          bucket: BuildBucket bucket. If None, defaults to current build's
              bucket.
          builder: BuildBucket builder. If None, defaults to current build's
              builder name.
          fields: BuildBucket Build proto message fields to include in the
              result. If None, defaults to api.buildbucket.DEFAULT_FIELDS.
          status: If set, will filter to builds matching this status.
          tags: If set, will filter to builds with these tags.
          max_age: Max age of builds to return.
          n: Number of builds to retrieve.
          timeout: Timeout for buildbucket query.
        """
        predicate = builds_service_pb2.BuildPredicate()
        predicate.builder.project = project or self.m.buildbucket.build.builder.project
        predicate.builder.bucket = bucket or self.m.buildbucket.build.builder.bucket
        predicate.builder.builder = builder or self.m.buildbucket.build.builder.builder
        if status is not None:
            predicate.status = status

        if tags:
            for key, value in tags:
                predicate.tags.append(
                    common_pb2.StringPair(key=key, value=value),
                )

        if max_age is not None:
            predicate.create_time.start_time.FromDatetime(
                self.m.time.utcnow() - max_age
            )

        search_fields: Set[str] = (
            frozenset(fields) if fields else self.m.buildbucket.DEFAULT_FIELDS
        )
        return self.m.buildbucket.search(
            predicate,
            limit=n,
            fields=search_fields,
            timeout=cast(int, timeout),
        )

    def last_build(
        self,
        project: str | None = None,
        bucket: str | None = None,
        builder: str | None = None,
        fields: Iterable[str] | None = None,
        status: common_pb2.Status | None = None,
        tags: Sequence[tuple[str, str]] = (),
        max_age: datetime.timedelta | None = None,
        timeout: datetime.timedelta | int | float = DEFAULT_SEARCH_TIMEOUT,
    ) -> build_pb2.Build | None:
        """Returns the build proto for a builder's most recent build.

        Args:
          project: LUCI project. If None, defaults to current build's project.
          bucket: BuildBucket bucket. If None, defaults to current build's
              bucket.
          builder: BuildBucket builder. If None, defaults to current build's
              builder name.
          fields: BuildBucket Build proto message fields to include in the
              result. If None, defaults to api.buildbucket.DEFAULT_FIELDS.
          status: If set, will return the last build with this status.
          tags: If set, will filter to builds with these tags.
          max_age: Max age of builds to return.
          timeout: Timeout for buildbucket query.
        """
        builds = self.last_n_builds(
            project=project,
            bucket=bucket,
            builder=builder,
            fields=fields,
            status=status,
            tags=tags,
            max_age=max_age,
            n=1,
            timeout=timeout,
        )

        if not builds:
            return None

        assert len(builds) == 1
        return builds[0]

    def display_builds(
        self,
        step_name: str,
        builds: Iterable[build_pb2.Build],
        raise_on_failure: bool = False,
    ) -> None:
        """Display build links and status for each input build.

        Optionally raise on build failure(s).

        Args:
            step_name (str): Name of build group to display in step name.
            builds (seq(buildbucket.v2.Build)): buildbucket Build objects.
                See recipe_engine/buildbucket recipe module for more info.
            raise_on_failure (bool): Raise InfraFailure or StepFailure on
                failure.

        Raises:
            InfraFailure: One or more input builds had infra failure. Takes
                priority over step failures.
            StepFailure: One or more of input builds failed.
        """
        with self.m.step.nest(step_name) as presentation:
            builds = sorted(
                builds,
                # Sort first by builder name, then by build ID.
                key=lambda b: (b.builder.builder, b.id),
            )

            failures = []
            infra_failures = []
            for i, b in enumerate(builds):
                builder = b.builder.builder

                # The only case where builder won't be set is if we're in a test
                # and the builder hasn't been fully specified in test data. We
                # don't need to fail in those cases.
                if not builder and self._test_data.enabled:
                    builder = f"testing-builder-{i}"  # pragma: no cover

                with self.m.step.nest(builder) as pres:
                    pres.links[str(b.id)] = self.m.buildbucket.build_url(build_id=b.id)
                    if b.status in (common_pb2.INFRA_FAILURE, common_pb2.CANCELED):
                        pres.status = self.m.step.EXCEPTION
                        infra_failures.append(b)
                    elif b.status == common_pb2.FAILURE:
                        pres.status = self.m.step.FAILURE
                        failures.append(b)
                    else:
                        if b.status != common_pb2.SUCCESS:
                            # For any other status, use warning color.
                            pres.status = self.m.step.WARNING
                        continue

            num_failed = len(failures) + len(infra_failures)
            if num_failed == 0:
                return

            failure_message_parts = []

            # If the build failed, include it in the final message, truncating
            # its summary_markdown. This is a very conservative estimate about
            # how much of each build's summary we should truncate.
            truncate_length = self.MAX_SUMMARY_SIZE / (2 * num_failed)
            current_length = 0
            for b in infra_failures + failures:
                failure_message_part = self._summary_section(b, truncate_length)
                # Don't add messages which would exceed the max summary size.
                # Include a small buffer for the truncation message and final
                # message wrapper.
                if (
                    len(failure_message_part) + current_length
                    > self.MAX_SUMMARY_SIZE - 100
                ):
                    failure_message_parts.append(
                        "(truncated, see individual subbuilds for more info)"
                    )
                    break
                failure_message_parts.append(failure_message_part)
                # Add the length of the failure_message_part to the
                # current_length plus 2 for the newline characters that will
                # join the parts in the final message.
                current_length += len(failure_message_part) + 2

            if not raise_on_failure:  # pragma: no cover
                return

            # If there were any infra failures, raise purple.
            if infra_failures:
                presentation.status = self.m.step.EXCEPTION
                exception_type = self.m.step.InfraFailure
            # Otherwise if there were any step failures, raise red.
            else:
                presentation.status = self.m.step.FAILURE
                exception_type = self.m.step.StepFailure

        failure_message = "\n\n".join(failure_message_parts)
        raise exception_type(
            f"{pluralize('build', num_failed)} failed:\n\n{failure_message}",
        )

    def _parse_build_commit_ids(
        self, builds: Iterable[build_pb2.Build]
    ) -> OrderedDict[str, OrderedDict[str, bool]]:
        retmap = OrderedDict()
        # builds are sorted from newest to oldest.
        for build in builds:
            if build.builder.builder not in retmap:
                retmap[build.builder.builder] = OrderedDict()
            if build.input.gitiles_commit.id not in retmap[build.builder.builder]:
                retmap[build.builder.builder][build.input.gitiles_commit.id] = False
            # commit is considered green if there exist a green build, regardless of
            # how many failed builds in the past.
            retmap[build.builder.builder][build.input.gitiles_commit.id] = retmap[
                build.builder.builder
            ][build.input.gitiles_commit.id] or (
                build.status and build.status == common_pb2.Status.SUCCESS
            )

        for builder, results in retmap.items():
            log = "\n".join(results)
            step_result = self.m.step.empty(f"commits from {builder}")
            step_result.presentation.logs["stdout"] = log
        return retmap

    def _find_green_commits(
        self,
        commit_history: Iterable[str],
        commit_status_map: Mapping[str, Mapping[str, bool]],
    ) -> OrderedDict[str, OrderedDict[str, None]]:
        # Use OrderedDict instead of set so we can have sorted commit hashes in the log.
        retmap = OrderedDict()
        for builder in commit_status_map:
            # Use it as a orderedset.
            green_commits = OrderedDict()
            status = False
            for commit in commit_history:
                if commit in commit_status_map[builder]:
                    status = commit_status_map[builder][commit]
                if status:
                    green_commits[commit] = None
            log = "\n".join(green_commits)
            step_result = self.m.step.empty(f"green commits from {builder}")
            step_result.presentation.logs["stdout"] = log
            retmap[builder] = green_commits
        return retmap

    def find_common_green_commits_exact(
        self,
        project: str | None = None,
        bucket: str | None = None,
        builders: Sequence[str] | None = None,
        max_age: datetime.timedelta = datetime.timedelta(days=1),
        n: int = 10,
        timeout: datetime.timedelta | int | float = DEFAULT_SEARCH_TIMEOUT,
        step_name: str | None = None,
    ) -> list[str]:
        """Read the build results from the input builders, and find and return
        the list of common gitiles_commit ids which are BUILT and green on
        all input builders.

        Args:
          project: LUCI project. If None, defaults to current build's project.
          bucket: BuildBucket bucket. If None, defaults to current build's
              bucket.
          builders: List of buildBucket builders. If None, this function will do
              nothing.
          max_age: Max age of builds to return.
          n: Max number of builds to look up per builder.
          timeout: Timeout for buildbucket query.

        Returns:
          List of candidate commits, new to old.
        """
        if not step_name:
            step_name = "lookup build history"
        assert builders is not None
        green_commit_map = None
        with self.m.step.nest(step_name):
            for builder in builders:
                builder_id = builder_common_pb2.BuilderID(
                    project=project or self.m.buildbucket.build.builder.project,
                    bucket=bucket or self.m.buildbucket.build.builder.bucket,
                    builder=builder,
                )
                build_predicate = builds_service_pb2.BuildPredicate(
                    builder=builder_id,
                    include_experimental=True,
                )
                build_predicate.create_time.start_time.FromDatetime(
                    self.m.time.utcnow() - max_age
                )
                builds = self.m.buildbucket.search(
                    predicate=build_predicate,
                    step_name=f"lookup existing builds for {builder}",
                    limit=n,
                    timeout=cast(int, timeout),
                )
                green_commits = OrderedDict()
                commit_status_map = self._parse_build_commit_ids(builds)
                for _, results in commit_status_map.items():
                    for commit, status in results.items():
                        if status:
                            green_commits[commit] = None
                if green_commit_map is None:
                    green_commit_map = green_commits
                else:
                    # Do intersection
                    temp_map = OrderedDict()
                    for commit in green_commits.keys():
                        if commit in green_commit_map.keys():
                            temp_map[commit] = None
                    green_commit_map = temp_map
        return [] if not green_commit_map else list(green_commit_map.keys())

    def find_common_green_commits(
        self,
        project: str | None = None,
        bucket: str | None = None,
        builders: Sequence[str] | None = None,
        commits_history: Sequence[str] | None = None,
        max_age: datetime.timedelta = datetime.timedelta(days=1),
        n: int = 10,
        timeout: datetime.timedelta | int | float = DEFAULT_SEARCH_TIMEOUT,
        step_name: str | None = None,
    ) -> list[str]:
        """Read the build results from the input builders, and find and return
        the list of common gitiles_commit's commits which are green on
        all input builders. This function is used by clang prod builders to
        determine which clang commit to build by using build status from clang
        CI builders.

        The definition of a green commit is that a commit that is built by a builder
        and it passed, or a commit that is between 2 commits which are built by builders
        and passed.

        Args:
          project: LUCI project. If None, defaults to current build's project.
          bucket: BuildBucket bucket. If None, defaults to current build's
              bucket.
          builders: List of buildBucket builders. If None, this function will do
              nothing.
          commits_history: List of commit history.
          max_age: Max age of builds to return.
          n: Max number of builds to look up per builder.
          timeout: Timeout for buildbucket query.

        Returns:
          List of candidate commits, new to old.
        """

        if not step_name:
            step_name = "lookup build history"
        assert builders is not None
        assert commits_history is not None
        green_commits_map = {}
        with self.m.step.nest(step_name):
            build_predicate_list = []
            for builder in builders:
                builder_id = builder_common_pb2.BuilderID(
                    project=project or self.m.buildbucket.build.builder.project,
                    bucket=bucket or self.m.buildbucket.build.builder.bucket,
                    builder=builder,
                )
                build_predicate = builds_service_pb2.BuildPredicate(
                    builder=builder_id,
                    include_experimental=True,
                )
                build_predicate.create_time.start_time.FromDatetime(
                    self.m.time.utcnow() - max_age
                )
                build_predicate_list.append(build_predicate)
            builds = self.m.buildbucket.search_with_multiple_predicates(
                predicate=build_predicate_list,
                step_name="lookup existing builds",
                limit=n,
                timeout=cast(int, timeout),
            )
            commit_status_map = self._parse_build_commit_ids(builds)
            green_commits_map = self._find_green_commits(
                commits_history, commit_status_map
            )

        candidate_commits = []
        if green_commits_map:
            for commit in commits_history:
                # If green_commits_map is empty, the all function will return True.
                green_on_all_builders = all(
                    commit in gc for gc in green_commits_map.values()
                )
                if green_on_all_builders:
                    candidate_commits.append(commit)
                    break
        return candidate_commits

    def _summary_section(
        self, build: build_pb2.Build, truncate_length: int | float
    ) -> str:
        url = self.m.buildbucket.build_url(build_id=build.id)
        failure_header = f"[{build.builder.builder}]({url})"
        if build.status == common_pb2.INFRA_FAILURE:
            failure_header += " (infra failure)"

        summary = self.summary_message(
            build.summary_markdown.strip(),
            truncation_message="(truncated)",
            escape_markdown=False,
            truncate_length=truncate_length,
        )
        # Don't include an empty summary, or any summaries if we'll
        # have to truncate them by so much that they won't contain much
        # useful information.
        if truncate_length < 75 or not summary:
            return failure_header
        return failure_header + f":\n\n{summary}"

    def summary_message(
        self,
        raw_text: str,
        truncation_message: str = "(truncated)",
        max_line_length: int = 400,
        truncate_length: int | float | None = None,
        escape_markdown: bool = True,
    ) -> str:
        """Return a `summary_markdown`-friendly message from raw text.

        Args:
            raw_text (str): Raw text to convert to summary message.
            truncation_message (str): Message to attach to end of summary message
                if the message was truncated.
            max_line_length (int): Truncate lines containing more than this
                number of bytes.
            truncate_length (int): Maximum length of the summary message.
            escape_markdown (bool): Whether to surround the summary in triple
                backticks, causing it to render as raw monospace text in the
                LUCI UI.
        """
        if not truncate_length:
            truncate_length = (
                self.MAX_SUMMARY_SIZE
                # Include an extra buffer so that a parent build can expose its
                # child's summary as its own summary, with a prefix.
                - 150
                # Include an extra buffer for potential autocorrelator messages.
                - 750
            )
        # Make space for the truncation message plus two newline characters.
        truncate_length -= len(truncation_message) + 2
        dots = "..."
        truncated_line = False
        failure_lines = []
        for line in raw_text.rstrip().split("\n"):
            if len(line.encode("utf-8")) > max_line_length:
                line = unicode_truncate(line, max_line_length - len(dots)) + dots
                truncated_line = True
            failure_lines.append(line)
        final_summary = "\n".join(failure_lines)
        if len(final_summary) > truncate_length:
            final_summary = (
                unicode_truncate(final_summary, truncate_length - len(dots)) + dots
            )
        elif not truncated_line:
            # No need to include a truncation warning if we didn't truncate
            # any lines or the entire failure summary.
            truncation_message = ""

        # Render the error details as code in the Milo build summary so
        # that whitespace is respected; otherwise it would be ignored
        # by Milo's markdown renderer.
        if escape_markdown:
            # We use 4 backticks instead of 3 so that if the inner summary text
            # contains any triple backticks (e.g. from nested code blocks), they
            # don't accidentally close this outer code block.
            final_summary = f"````\n{final_summary}\n````"

        return final_summary + (
            f"\n\n{truncation_message}" if truncation_message else ""
        )

    def trigger_tryjobs(
        self,
        step_name: str,
        builders: Sequence[builder_common_pb2.BuilderID | str],
        gerrit_change: common_pb2.GerritChange | None = None,
        properties: Mapping[str, Any] | None = None,
        include_sub_invs: bool = False,
        can_outlive_parent: bool | None = None,
    ) -> list[str]:
        """Trigger tryjobs on Buildbucket.

        Args:
            step_name: Name of the nested step.
            builders: List of BuilderIDs or "project/bucket/builder" strings.
            gerrit_change: Gerrit change to associate with the builds.
            properties: Input properties for the builds.
            include_sub_invs: Whether to include sub-invocations in ResultDB.
            can_outlive_parent: Whether the scheduled builds can outlive the
                current build.
        """
        reqs = []
        for builder in builders:
            if isinstance(builder, str):
                parts = builder.split("/")
                if len(parts) != 3:
                    raise ValueError(f"invalid builder string {builder}")
                project, bucket, builder_name = parts
            else:
                project = builder.project
                bucket = builder.bucket
                builder_name = builder.builder

            req = self.m.buildbucket.schedule_request(
                builder=builder_name,
                project=project,
                bucket=bucket,
                # Emulate "Choose Tryjobs" plugin.
                gerrit_changes=[gerrit_change] if gerrit_change else [],
                properties=properties or {},
                # Use the server-defined settings rather than inheriting the
                # parent build's settings. The parent build's settings should
                # not necessarily match the tryjobs' settings, e.g. when
                # crossing infrastructures.
                exe_cipd_version=None,
                experimental=common_pb2.UNSET,
                inherit_buildsets=False,
                gitiles_commit=cast(common_pb2.GitilesCommit, None),
                priority=None,
                can_outlive_parent=can_outlive_parent,
            )
            reqs.append(req)

        if not reqs:
            return []

        with self.m.step.nest(step_name):
            builds = self.m.buildbucket.schedule(
                reqs,
                step_name="schedule",
                # Don't propagate ResultDB data from the tryjobs by default.
                # It may be useful, but it can result in a huge amount of
                # ResultDB data if we're running many tryjobs. We also don't
                # want to pollute our ResultDB data with data from other
                # projects.
                include_sub_invs=include_sub_invs,
            )
        return [str(b.id) for b in builds]

    def collect_tryjobs(
        self,
        step_name: str,
        build_ids: Sequence[int | str],
        gerrit_url: str | None = None,
        tryjobs_type_name: str = "tryjob",
        timeout: int | None = None,
        raise_on_failure: bool = True,
    ) -> dict[int, build_pb2.Build]:
        """Collect tryjobs and raise StepFailure if any fail.

        Args:
            step_name: Name of the nested step.
            build_ids: List of build IDs to collect.
            gerrit_url: Optional URL to the Gerrit change for the error message.
            tryjobs_type_name: Term to use for tryjobs in the error message.
            timeout: Timeout in seconds.
            raise_on_failure: Whether to raise on build failure(s).
        """
        with self.m.step.nest(step_name):
            builds = self.m.buildbucket.collect_builds(
                step_name="collect",
                build_ids=[int(bid) for bid in build_ids],
                timeout=timeout,
            )
            try:
                self.display_builds(
                    step_name="display",
                    builds=builds.values(),
                    raise_on_failure=raise_on_failure,
                )
            except self.m.step.StepFailure:
                failed_tryjobs = [
                    b.builder.builder
                    for b in builds.values()
                    if b.status != common_pb2.SUCCESS
                ]
                gerrit_suffix = f": see [gerrit UI]({gerrit_url})" if gerrit_url else ""
                raise self.m.step.StepFailure(
                    f"{pluralize(tryjobs_type_name, len(failed_tryjobs))} failed{gerrit_suffix}:\n\n"
                    + "\n".join([f"- {t}" for t in failed_tryjobs])
                )
            return builds


def unicode_truncate(string: str, max_bytes: int | float) -> str:
    """Truncates a string while avoiding splitting unicode characters.

    The resulting string will have have len() <= max_bytes and will contain
    valid UTF-8.
    """
    chars = []
    byte_count = 0
    for unicode_char in string:
        byte_count += len(unicode_char.encode())
        if byte_count > max_bytes:
            break
        chars.append(unicode_char)
    return "".join(chars)
