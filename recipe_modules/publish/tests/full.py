# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import publish as publish_module
from RECIPE_MODULES.recipe_engine import json as json_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    publish: publish_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    json: json_module.TEST_API


def RunSteps(api: DEPS) -> None:
    api.publish.release(
        "propose release",
        "product",
        "0.1.2.3",
        "channel",
        publish_host="publish.googleapis.com",
        rollout_pct=100,
        no_gi_build=True,
        urgent_update=True,
        switch_channel="switch-channel",
    )
    api.publish.release(
        "stop rollout",
        "product",
        "0.1.2.3",
        "channel",
        stop_rollout=True,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.step_data(
            "propose release",
            api.json.output({"proposal": "http://releases/proposal"}),
        )
        + api.step_data(
            "stop rollout",
            api.json.output({"proposal": "http://releases/stop-proposal"}),
        )
    )
