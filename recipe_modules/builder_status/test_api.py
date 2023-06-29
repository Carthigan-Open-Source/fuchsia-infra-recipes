# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Test API for builder_status."""

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from recipe_engine import recipe_test_api


class BuilderStatusTestApi(recipe_test_api.RecipeTestApi):
    """Test API for builder_status."""

    def scheduled(self):
        return build_pb2.Build(status=common_pb2.SCHEDULED)

    def running(self):
        return build_pb2.Build(status=common_pb2.STARTED)

    def failure(self):
        return build_pb2.Build(status=common_pb2.FAILURE)

    def infra_failure(self):
        return build_pb2.Build(status=common_pb2.INFRA_FAILURE)

    def passed(self):
        return build_pb2.Build(status=common_pb2.SUCCESS)
