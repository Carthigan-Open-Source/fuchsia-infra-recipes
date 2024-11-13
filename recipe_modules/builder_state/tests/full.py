# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# Must keep this file or else recipe engine complains that StatusApi has no
# test coverage.

import json
from recipe_engine import post_process

DEPS = [
    "fuchsia/builder_state",
    "recipe_engine/properties",
]


def RunSteps(api):
    state = api.builder_state.fetch_previous_state()
    api.builder_state.save(state)


def GenTests(api):
    yield (
        api.test("basic")
        + api.builder_state({"foo": "bar"})
        + api.post_process(post_process.MustRun, "fetch previous build state")
        + api.post_process(
            post_process.PropertyMatchesCallable,
            "state",
            lambda value: json.loads(value) == {"foo": "bar"},
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("purge")
        + api.properties(**{"$fuchsia/builder_state": {"purge": True}})
        + api.post_process(
            post_process.DoesNotRun,
            "fetch previous build state",
        )
        + api.post_process(
            post_process.PropertyMatchesCallable,
            "state",
            lambda value: json.loads(value) == {},
        )
        + api.post_process(post_process.DropExpectation)
    )
