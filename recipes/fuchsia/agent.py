# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for running agents in infrastructure."""

from __future__ import annotations

from PB.recipes.fuchsia.fuchsia.eval import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/checkout",
    "fuchsia/raw_result",
    "recipe_engine/context",
    "recipe_engine/properties",
    "recipe_engine/resultdb",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api, props):
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
        attributes=props.checkout_attributes,
    )
    with api.context(cwd=checkout.root_dir):
        cmd = [checkout.root_dir / props.script]
        api.step(
            "run " + props.script,
            api.resultdb.wrap(cmd, require_build_inv=False),
        )


def GenTests(api):
    def properties(
        manifest="minimal",
        remote="https://fuchsia.googlesource.com/manifest",
        checkout_attributes=None,
        **kwargs,
    ):
        return api.properties(
            manifest=manifest,
            remote=remote,
            script="foo.sh",
            checkout_attributes=checkout_attributes or [],
            **kwargs,
        )

    yield (api.test("basic") + properties())
