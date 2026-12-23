# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Check the status of builders."""

from __future__ import annotations

import dataclasses
import datetime
import functools
from collections.abc import Sequence
from typing import TYPE_CHECKING

from recipe_engine import recipe_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    builder_common as builder_common_pb2,
    common as common_pb2,
    project_config as bb_pb2,
)

import RECIPE_MODULES.fuchsia.buildbucket_util.api as buildbucket_util

if TYPE_CHECKING:
    from . import DEPS, TEST_API


@dataclasses.dataclass
class BuilderStatus:
    _api: recipe_api.RecipeApi

    project: str
    bucket: str
    builder: str

    exists: bool
    builds: tuple

    incomplete_included: bool
    canceled_included: bool

    @property
    def link(self) -> str:
        return self._api.buildbucket.builder_url(
            project=self.project,
            bucket=self.bucket,
            builder=self.builder,
        )


class BuilderStatusApi(recipe_api.RecipeApi):
    """Check the status of builders."""

    m: DEPS
    test_api: TEST_API

    BuilderStatus = BuilderStatus

    @functools.cache
    def _buildbucket_config(self, project: str) -> bb_pb2.BuildbucketCfg:
        return self.m.luci_config.buildbucket(project=project)

    def buildbucket_config(self, project: str | None = None) -> bb_pb2.BuildbucketCfg:
        return self._buildbucket_config(
            project or self.m.buildbucket.build.builder.project
        )

    def _does_builder_exist(
        self,
        project: str,
        bucket: str,
        builder: str,
    ) -> bool:
        this_builder = self.m.buildbucket.build.builder

        if (
            project == this_builder.project
            and bucket.removesuffix(".shadow")
            == this_builder.bucket.removesuffix(".shadow")
            and builder == this_builder.builder
        ):
            return True

        # Most test cases won't hinge on whether a builder exists, so if no buckets
        # or builders are present in the buildbucket config just pretend any
        # requested builders exist.
        bb_cfg = self.buildbucket_config(project)
        if self._test_data.enabled and not bb_cfg.buckets:
            return True

        return any(
            bkt.name == bucket and b.name == builder
            for bkt in bb_cfg.buckets
            for b in bkt.swarming.builders
        )

    # BuilderStatus is defined here but pylint thinks it isn't.
    def retrieve(
        self,
        project: str | None = None,
        bucket: str | None = None,
        builder: str | None = None,
        n: int = 10,
        include_incomplete: bool = True,
        include_canceled: bool = False,
        tags: Sequence[tuple[str, str]] = (),
        max_age: datetime.timedelta | None = None,
        timeout: datetime.timedelta | int | float = (
            buildbucket_util.DEFAULT_SEARCH_TIMEOUT
        ),
        assume_existence: bool = False,
        fields: Sequence[str] | None = None,
    ) -> BuilderStatus:
        """Returns the most recent n builds that match the given criteria.

        Args:
          project: LUCI project. If None, defaults to current build's project.
          bucket: BuildBucket bucket. If None, defaults to current build's
              bucket.
          builder: BuildBucket builder. If None, defaults to current build's
              builder name.
          n: Number of builds to retrieve.
          include_incomplete: If set, will include incomplete builds.
          include_canceled: If False, all other ended states should be included,
              just not canceled.
          tags: If set, will filter to builds with these tags.
          max_age: Max age of builds to return.
          timeout: Timeout for buildbucket query.
          fields: BuildBucket Build proto message fields to include in the
              result. If None, defaults to api.buildbucket.DEFAULT_FIELDS.
          assume_existence: If set, won't check the LUCI config to see if the
              requested builder already exists. (This makes the most sense when
              requesting status of the current builder.)
        """
        this_builder: builder_common_pb2.BuilderID = self.m.buildbucket.build.builder
        project: str = project or this_builder.project
        bucket: str = bucket or this_builder.bucket
        builder: str = builder or this_builder.builder

        exists = True
        if not assume_existence:
            exists = self._does_builder_exist(project, bucket, builder)

        builds: Sequence[build_pb2.Build] = ()
        if exists:
            status: common_pb2.Status | None = common_pb2.ENDED_MASK
            if include_incomplete:
                status = None

            # There's not a clean way to query for ended builds but exclude canceled
            # builds, so just add a buffer to the number of builds we retrieve then
            # remove the canceled builds later.
            fetch_n = n
            if not include_canceled:
                fetch_n = n * 2 + 10

            builds: Sequence[build_pb2.Build] = tuple(
                self.m.buildbucket_util.last_n_builds(
                    project=project,
                    bucket=bucket,
                    builder=builder,
                    status=status,
                    tags=tags,
                    n=fetch_n,
                    fields=fields,
                    max_age=max_age,
                    timeout=timeout,
                )
            )

            if not include_canceled:
                builds = tuple(b for b in builds if b.status != common_pb2.CANCELED)[:n]

            if self._test_data.enabled:
                for build in builds:
                    build.builder.project = project
                    build.builder.bucket = bucket
                    build.builder.builder = builder

        return BuilderStatus(
            _api=self.m,
            project=project,
            bucket=bucket,
            builder=builder,
            exists=exists,
            builds=builds,
            incomplete_included=include_incomplete,
            canceled_included=include_canceled,
        )

    def is_incomplete(self, status: BuilderStatus) -> bool:
        """Is a build running or scheduled?"""
        # This method doesn't make sense if incomplete builds weren't included
        # in the search.
        assert status.incomplete_included

        for build in status.builds:
            if build.status in (common_pb2.SCHEDULED, common_pb2.STARTED):
                return True
        return False

    def is_passing(self, status: BuilderStatus) -> bool:
        """Did the most recently completed build pass?"""
        for build in status.builds:
            if build.status in (common_pb2.SCHEDULED, common_pb2.STARTED):
                continue
            return build.status == common_pb2.SUCCESS
        return False

    def has_recently_passed(
        self,
        status: BuilderStatus,
        *,
        n: int | None = None,
    ) -> bool:
        """Has any recent build passed?"""
        # Most test cases want most builders to appear passing. Make that the default
        # in cases where test data was not supplied.
        if self._test_data.enabled and not status.builds:
            return True

        for i, build in enumerate(status.builds):
            if n and i >= n:
                break
            if build.status == common_pb2.SUCCESS:
                return True
        return False

    def has_recently_failed(
        self,
        status: BuilderStatus,
        *,
        n: int | None = None,
    ) -> bool:
        """Has any recent build failed?"""
        # Most test cases want most builders to appear passing. Make that the default
        # in cases where test data was not supplied.
        if self._test_data.enabled and not status.builds:
            return False

        for i, build in enumerate(status.builds):
            if n and i >= n:
                break
            if build.status in (
                common_pb2.FAILURE,
                common_pb2.INFRA_FAILURE,
                common_pb2.CANCELED,
            ):
                return True
        return False
