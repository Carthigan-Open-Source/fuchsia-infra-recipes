# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.chromium.org.luci.buildbucket.proto import (
    builds_service as builds_service_pb2,
)
from recipe_engine import recipe_api


class StateApi(recipe_api.RecipeApi):
    def fetch(self, limit=5):
        state = {}
        previous_runs = self.m.buildbucket.search(
            builds_service_pb2.BuildPredicate(
                builder=self.m.buildbucket.build.builder,
            ),
            fields=["output.properties"],
            limit=limit,
        )

        for run in previous_runs:
            try:
                previous_state = run.output.properties["state"]
            except ValueError:
                continue
            if previous_state:
                state = self.m.json.loads(previous_state)
                break
        return state

    def save(self, state):
        step = self.m.step("record state", [])
        step.presentation.properties["state"] = self.m.json.dumps(state)
