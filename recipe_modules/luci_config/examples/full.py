# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.chromium.org.luci.cq.api.config.v2 import cq as cq_pb2

DEPS = [
    "fuchsia/luci_config",
    "recipe_engine/buildbucket",
]


def RunSteps(api):
    assert api.luci_config.commit_queue()


def GenTests(api):
    yield (
        api.test("basic")
        + api.buildbucket.try_build()
        + api.luci_config.mock_config("commit-queue.cfg", cq_pb2.Config())
    )
