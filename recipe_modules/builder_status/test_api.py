# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Test API for builder_status."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from recipe_engine import recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
    project_config as bb_pb2,
)


class BuilderStatusTestApi(recipe_test_api.RecipeTestApi):
    """Test API for builder_status."""

    def buildbucket_config(
        self,
        *,
        project: str = "fuchsia",
        nesting: str | None = None,
        **kwargs: Sequence[str],
    ) -> recipe_test_api.TestData:
        if not kwargs:
            kwargs = {
                "ci": ("excluded", "test"),
                "try": ("excluded", "test"),
            }

        cfg = bb_pb2.BuildbucketCfg()
        for bucket_name, builder_names in kwargs.items():
            bucket = bb_pb2.Bucket(name=bucket_name)
            for builder_name in builder_names:
                builder = bb_pb2.BuilderConfig(name=builder_name)
                bucket.swarming.builders.append(builder)
            cfg.buckets.append(bucket)

        return self.m.luci_config.mock_config(
            project=project,
            config_name="cr-buildbucket.cfg",
            nesting=nesting,
            data=cfg,
        )

    def scheduled(self, **kwargs: Any) -> build_pb2.Build:
        return build_pb2.Build(status=common_pb2.SCHEDULED, **kwargs)

    def running(self, **kwargs: Any) -> build_pb2.Build:
        return build_pb2.Build(status=common_pb2.STARTED, **kwargs)

    def failure(self, **kwargs: Any) -> build_pb2.Build:
        return build_pb2.Build(status=common_pb2.FAILURE, **kwargs)

    def infra_failure(self, **kwargs: Any) -> build_pb2.Build:
        return build_pb2.Build(status=common_pb2.INFRA_FAILURE, **kwargs)

    def passed(self, **kwargs: Any) -> build_pb2.Build:
        return build_pb2.Build(status=common_pb2.SUCCESS, **kwargs)

    def canceled(self, **kwargs: Any) -> build_pb2.Build:
        return build_pb2.Build(status=common_pb2.CANCELED, **kwargs)
