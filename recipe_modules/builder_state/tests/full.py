# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# Must keep this file or else recipe engine complains that StatusApi has no
# test coverage.

from __future__ import annotations

import json

from recipe_engine import post_process

DEPS = [
    "fuchsia/builder_state",
    "recipe_engine/properties",
    "recipe_engine/step",
]


def RunSteps(api):
    with api.step.nest("nest"):
        state = api.builder_state.fetch_previous_state()
        api.builder_state.save(state)


def GenTests(api):
    yield (
        api.test("basic")
        + api.builder_state({"foo": "bar"}, prefix="nest")
        + api.post_process(post_process.MustRun, "nest.fetch previous build state")
        + api.post_process(
            post_process.PropertyMatchesCallable,
            "state",
            lambda check, value: check(json.loads(value) == {"foo": "bar"}),
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("purge")
        + api.properties(**{"$fuchsia/builder_state": {"purge": True}})
        + api.post_process(
            post_process.DoesNotRun,
            "nest.fetch previous build state",
        )
        + api.post_process(
            post_process.PropertyMatchesCallable,
            "state",
            lambda check, value: check(json.loads(value) == {}),
        )
        + api.post_process(post_process.DropExpectation)
    )
