# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    builds_service as builds_service_pb2,
)


class BuildbucketUtilApi(recipe_api.RecipeApi):
    """Module for high-level buildbucket utilities specific to Fuchsia infra."""

    @property
    def id(self):
        """A unique string identifier for the current build."""
        if self.m.led.launched_by_led:
            return self.m.led.run_id
        else:
            return str(self.m.buildbucket.build.id)

    @property
    def is_tryjob(self):
        """Whether the current build is running as a tryjob."""
        bucket_name = self.m.buildbucket.build.builder.bucket
        return bucket_name.endswith("try")

    @property
    def build_url(self):
        if self.m.led.launched_by_led:
            return "https://ci.chromium.org/swarming/task/%s?server=%s" % (
                self.m.swarming.task_id,
                self.m.buildbucket.build.infra.swarming.hostname,
            )
        else:
            return "https://ci.chromium.org/b/%d" % self.m.buildbucket.build.id


    def last_build(self, project, bucket, builder, fields=None, status=None):
        """Returns the build proto for a builder's most recent successful build.

        Returns None if no successful builds could be found.

        Args:
          project (str): LUCI project.
          bucket (str): BuildBucket bucket.
          builder (str): BuildBucket builder.
          fields (seq of str): BuildBucket Build proto message fields to include in
              the result. If None, defaults to api.buildbucket.DEFAULT_FIELDS.
          status (common_pb2.Status enum member): If set, will return the
              last build with this status.
        """
        predicate = builds_service_pb2.BuildPredicate()
        predicate.builder.project = project
        predicate.builder.bucket = bucket
        predicate.builder.builder = builder
        if status is not None:
            predicate.status = status

        fields = fields or self.m.buildbucket.DEFAULT_FIELDS
        builds = self.m.buildbucket.search(predicate, limit=1, fields=fields)
        if not builds:
            return None

        assert len(builds) == 1
        return builds[0]
