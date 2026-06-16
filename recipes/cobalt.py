# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and testing Cobalt."""

from __future__ import annotations

from PB.recipes.fuchsia.cobalt import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/raw_result",
    "recipe_engine/context",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api, props):
    checkout = api.checkout.with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    cobalt_project_name = props.jiri_project or "cobalt"

    # Start the cobalt build process.
    with api.context(cwd=checkout.project_path(cobalt_project_name)):
        api.step("setup", ["./cobaltb.py", "setup"])
        api.step("build", ["./cobaltb.py", "build"])
        api.step("lint", ["./cobaltb.py", "lint", "--all"])
        api.step("test", ["./cobaltb.py", "test"])


def GenTests(api):
    def properties():
        return api.properties(
            manifest="cobalt", remote="https://fuchsia.googlesource.com/manifest"
        )

    yield api.buildbucket_util.test("ci") + properties()

    yield api.buildbucket_util.test("cq_try", tryjob=True) + properties()
