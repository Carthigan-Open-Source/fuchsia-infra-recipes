# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for voting Dependency_Satisfied +1 on CLs which has all their dependencies submitted."""

from __future__ import annotations

from PB.recipes.fuchsia.gerrit_dependency_satisfy import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/gerrit_dependency_satisfy",
    "fuchsia/raw_result",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api, props):
    return api.gerrit_dependency_satisfy(
        opts=props.gerrit_dependency_satisfy_options,
        dry_run=props.dry_run,
    )


def GenTests(api):
    yield api.test("default")
