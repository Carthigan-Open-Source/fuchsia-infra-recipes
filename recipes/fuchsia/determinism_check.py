# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""determinism_check.py - Runs two builds with the same checkout and compares
their output to validate the build produces deterministic blobs.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.fuchsia.determinism_check import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.checkout.api import FuchsiaCheckoutResults
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    file as file_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    checkout: checkout_module.API
    file: file_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

# From the Fuchsia source tree
_COMPARE_SCRIPT = "build/scripts/compare-build-dirs.sh"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    # Build twice to the same output dir, and move it to a
    # backup location each time.
    with api.step.nest("build 1"):
        saved_build_dir_1 = run_build(api, checkout, props)

    with api.step.nest("build 2"):
        saved_build_dir_2 = run_build(api, checkout, props)

    compare_script = checkout.root_dir / _COMPARE_SCRIPT
    api.step(
        "compare built artifacts",
        [compare_script, saved_build_dir_1, saved_build_dir_2],
    )


def run_build(
    api: DEPS, checkout: FuchsiaCheckoutResults, props: InputProperties
) -> config_types.Path:
    """Performs a single build of fuchsia.

    Returns:
      A backup location of the build output dir.
    """
    build_results = api.build.with_options(
        checkout, fint_params_path=props.fint_params_path
    )
    assert build_results is not None

    # Save it to a backup location, so we can rebuild over the original
    # location.
    new_build_dir = api.path.mkdtemp()
    api.file.move(
        f"move outdir to {new_build_dir}", build_results.build_dir, new_build_dir
    )
    return new_build_dir


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    properties = {
        "manifest": "minimal",
        "remote": "https://fuchsia.googlesource.com/manifest",
        "fint_params_path": "fint_params/core.textproto",
    }

    # Test case for deterministic builds.
    yield (
        api.buildbucket_util.test("deterministic_build", tryjob=False)
        + api.properties(InputProperties(**properties))
    )

    # Test case where builds contain differences.
    yield (
        api.buildbucket_util.test("differences_found", tryjob=False, status="FAILURE")
        + api.step_data(
            "compare built artifacts",
            retcode=1,
        )
        + api.properties(InputProperties(**properties))
    )
