# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Check the status of builders."""

import dataclasses
import functools
from typing import Optional

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from recipe_engine import recipe_api


@dataclasses.dataclass
class BuilderStatus:
    project: str
    bucket: str
    builder: str

    exists: bool
    builds: tuple

    incomplete_included: bool

    @property
    def link(self):
        return (
            f"https://ci.chromium.org/ui/p/{self.project}/builders/"
            f"{self.bucket}/{self.builder}"
        )


class BuilderStatusApi(recipe_api.RecipeApi):
    """Check the status of builders."""

    @functools.cached_property
    def buildbucket_config(self):
        return self.m.luci_config.buildbucket()

    def _does_builder_exist(
        self,
        project: str,
        bucket: str,
        builder: str,
    ):
        if project != self.m.buildbucket.build.builder.project:
            raise Exception("only the current project is supported")  # pragma: no cover

        # Most test cases won't hinge on whether a builder exists, so if no buckets
        # or builders are present in the buildbucket config just pretend any
        # requested builders exist.
        if self._test_data.enabled and not self.buildbucket_config.buckets:
            return True

        return any(
            bkt.name == bucket and b.name == builder
            for bkt in self.buildbucket_config.buckets
            for b in bkt.swarming.builders
        )

    def retrieve(
        self,
        project: Optional[str] = None,
        bucket: Optional[str] = None,
        builder: Optional[str] = None,
        n: int = 10,
        include_incomplete: bool = True,
    ) -> BuilderStatus:
        this_builder = self.m.buildbucket.build.builder
        project = project or this_builder.project
        bucket = bucket or this_builder.bucket
        builder = builder or this_builder.builder

        exists = self._does_builder_exist(project, bucket, builder)

        builds = ()
        if exists:
            status = None if include_incomplete else common_pb2.ENDED_MASK

            builds = tuple(
                self.m.buildbucket_util.last_n_builds(
                    project=project,
                    bucket=bucket,
                    builder=builder,
                    status=status,
                    n=n,
                    fields=("status",),
                )
            )

        return BuilderStatus(
            project=project,
            bucket=bucket,
            builder=builder,
            exists=exists,
            builds=builds,
            incomplete_included=include_incomplete,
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

    def has_recently_passed(self, status: BuilderStatus) -> bool:
        """Has any recent build passed?"""
        # Most test cases want most builders to appear passing. Make that the default
        # in cases where test data was not supplied.
        if self._test_data.enabled and not status.builds:
            return True

        for build in status.builds:
            if build.status == common_pb2.SUCCESS:
                return True
        return False
