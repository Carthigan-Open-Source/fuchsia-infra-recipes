# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""compare_builds.py - Runs two builds with the same checkout and compares their
output to validate the build produces consistent outputs.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.recipes.fuchsia.fuchsia.compare_builds import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.build.api import FuchsiaBuildResults
from RECIPE_MODULES.fuchsia.checkout.api import FuchsiaCheckoutResults
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    file as file_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    checkout: checkout_module.API
    file: file_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

# From the Fuchsia source tree
_COMPARE_SCRIPT = "build/scripts/compare-build-dirs.sh"

# TODO(fangism): get list of build subdirs to examine from a manifest
_COMPARE_SUBDIRS = [
    "gen/build/bazel/workspace/bazel-out",
]

# Local-only consistency builds (e.g. without Bazel RBE) can exceed the
# default 90-minute per-build timeout.
_DEFAULT_BUILD_TIMEOUT_SECS = 120 * 60


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    output_root = checkout.root_dir / "out"

    timeout_secs = props.build_timeout_secs or _DEFAULT_BUILD_TIMEOUT_SECS

    # Build twice to different output dirs.
    # TODO(fangism): parallelize with futures API
    with api.step.nest("build 1"):
        build_dir_1 = output_root / "build-1"
        api.file.ensure_directory("mkdir", build_dir_1)
        run_build(api, checkout, props.fint_params_path, build_dir_1, timeout_secs)

    with api.step.nest("build 2"):
        build_dir_2 = output_root / "build-2"
        api.file.ensure_directory("mkdir", build_dir_2)
        run_build(api, checkout, props.fint_params_path_2, build_dir_2, timeout_secs)

    compare_script = checkout.root_dir / _COMPARE_SCRIPT
    for subdir in _COMPARE_SUBDIRS:
        api.step(
            f"compare built artifacts in {subdir}",
            [compare_script, build_dir_1 / subdir, build_dir_2 / subdir],
        )


def run_build(
    api: DEPS,
    checkout: FuchsiaCheckoutResults,
    fint_params_path: str,
    build_dir: config_types.Path,
    timeout_secs: int,
) -> FuchsiaBuildResults | None:
    """Performs a single build of fuchsia.

    Returns:
      A backup location of the build output dir.
    """
    return api.build.with_options(
        checkout,
        fint_params_path=fint_params_path,
        build_dir=build_dir,
        timeout_secs=timeout_secs,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    properties = {
        "manifest": "minimal",
        "remote": "https://fuchsia.googlesource.com/manifest",
        "fint_params_path": "fint_params/core.textproto",
        "fint_params_path_2": "fint_params/core_with_rbe.textproto",
    }

    # Test case for matching builds.
    yield (
        api.buildbucket_util.test("matching_build", tryjob=False)
        + api.properties(InputProperties(**properties))
    )

    # Test case with an explicit per-build timeout override.
    yield (
        api.buildbucket_util.test("custom_timeout", tryjob=False)
        + api.properties(InputProperties(**properties, build_timeout_secs=150 * 60))
        + api.post_process(
            post_process.StepCommandContains,
            "build 1.build.ninja",
            ["--timeout", "9060s"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "build 2.build.ninja",
            ["--timeout", "9060s"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test case where builds contain differences.
    yield (
        api.buildbucket_util.test("mismatched_builds", tryjob=False, status="FAILURE")
        + api.step_data(
            f"compare built artifacts in {_COMPARE_SUBDIRS[0]}",
            retcode=1,
        )
        + api.properties(InputProperties(**properties))
    )
