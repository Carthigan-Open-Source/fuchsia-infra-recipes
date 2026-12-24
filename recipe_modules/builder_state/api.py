# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from recipe_engine import recipe_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    builds_service as builds_service_pb2,
    common as common_pb2,
)
from PB.recipe_modules.fuchsia.builder_state.properties import InputProperties

if TYPE_CHECKING:
    from . import DEPS, TEST_API


class BuilderStateApi(recipe_api.RecipeApi):
    """Provides common logic for passing generic "state" data between
    sequential builds of a single builder.

    `state` can be any JSON-serializable Python object.
    """

    m: DEPS
    test_api: TEST_API

    def __init__(self, props: InputProperties, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._purge = props.purge

    def fetch_previous_state(self, limit: int = 5) -> dict:
        """Fetch the state of the previous build of the current builder.

        Looks at the last `limit` builds in case the immediately previous
        build did not save its state (for example, because it infra-failed
        before it was able to save its state).
        """
        if self._purge:
            return {}

        state = {}
        previous_runs = self.m.buildbucket.search(
            builds_service_pb2.BuildPredicate(
                builder=self.m.buildbucket.build.builder,
                status=common_pb2.ENDED_MASK,  # Include only completed builds.
            ),
            fields={"output.properties"},
            limit=limit,
            step_name="fetch previous build state",
        )

        for run in previous_runs:
            try:
                previous_state = run.output.properties["state"]
            except ValueError:
                continue
            if previous_state:
                assert isinstance(previous_state, str)
                state = self.m.json.loads(previous_state)
                break

        return state

    def save(self, state: Any, step_name: str = "record state") -> None:
        """Save the current build's state to an output property.

        So that it can be fetched by the next build.
        """
        step = self.m.step.empty(step_name)
        step.presentation.properties["state"] = self.m.json.dumps(state)
