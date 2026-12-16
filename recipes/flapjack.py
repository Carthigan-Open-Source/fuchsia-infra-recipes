# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running Flapjack static analysis on CLs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb
from PB.recipes.fuchsia.flapjack import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    flapjack as flapjack_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    flapjack: flapjack_module.API
    git_checkout: git_checkout_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb.RawResult:
    if props.use_git_checkout:
        # Check out only the repository under review. git_checkout applies the
        # Gerrit patch when `repo` matches the triggering change, so derive the
        # repo from the change rather than from a property; this lets one
        # builder serve several standalone repositories.
        gerrit_changes = api.buildbucket.build.input.gerrit_changes
        if not gerrit_changes:
            raise api.step.StepFailure(
                "use_git_checkout requires a tryjob (Gerrit trigger)."
            )
        change = gerrit_changes[0]
        repo = f"https://{change.host.replace('-review', '')}/{change.project}"
        checkout_root, _ = api.git_checkout(repo=repo)
    else:
        checkout = api.checkout.fuchsia_with_options(
            manifest=props.manifest or "flower",
            remote=props.remote or "https://fuchsia.googlesource.com/integration",
            use_incremental_cache=True,
        )
        checkout_root = checkout.root_dir

    return api.flapjack(
        checkout_root=checkout_root,
        flapjack_version=props.flapjack_version,
        gcp_project=props.gcp_project,
        config_name=props.config_name,
    )


def GenTests(api: TEST_DEPS) -> Any:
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
    yield (
        api.buildbucket_util.test(
            "git_checkout_infra_repo",
            tryjob=True,
            git_repo="https://fuchsia.googlesource.com/infra/infra",
        )
        + api.properties(InputProperties(use_git_checkout=True))
        + api.post_check(post_process.MustRun, "checkout")
        + api.post_check(post_process.DoesNotRun, "checkout.jiri init")
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.buildbucket_util.test(
            "git_checkout_requires_tryjob",
            tryjob=False,
            status="FAILURE",
        )
        + api.properties(InputProperties(use_git_checkout=True))
        + api.post_check(
            post_process.SummaryMarkdownRE,
            "use_git_checkout requires a tryjob",
        )
        + api.post_process(post_process.DropExpectation)
    )
