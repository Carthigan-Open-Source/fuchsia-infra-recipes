# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running Flapjack static analysis on CLs."""

from __future__ import annotations

from typing import Any

from recipe_engine import post_process

from PB.recipes.fuchsia.flapjack import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/flapjack",
    "fuchsia/raw_result",
    "recipe_engine/buildbucket",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: Any, props: InputProperties) -> None:
    manifest = props.manifest
    remote = props.remote
    if not manifest and not remote:
        gerrit_changes = api.buildbucket.build.input.gerrit_changes
        if any("internal" in c.host for c in gerrit_changes):
            manifest = "fuchsia/flower"
            remote = "https://turquoise-internal.googlesource.com/integration"

    checkout = api.checkout.fuchsia_with_options(
        manifest=manifest or "flower",
        remote=remote or "https://fuchsia.googlesource.com/integration",
    )

    api.flapjack(
        checkout_root=checkout.root_dir,
        flapjack_version=props.flapjack_version,
        gcp_project=props.gcp_project,
        config_name=props.config_name,
    )


def GenTests(api: Any) -> Any:
    yield (
        api.buildbucket_util.test("basic", tryjob=True)
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "internal_host",
            tryjob=True,
            git_repo="https://turquoise-internal.googlesource.com/fuchsia",
        )
        + api.post_process(post_process.DropExpectation)
    )
