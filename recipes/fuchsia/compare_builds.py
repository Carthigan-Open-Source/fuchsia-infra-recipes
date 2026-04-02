# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""compare_builds.py - Runs two builds with the same checkout and compares their
output to validate the build produces consistent outputs.
"""

from __future__ import annotations

from PB.recipes.fuchsia.fuchsia.compare_builds import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/raw_result",
    "recipe_engine/file",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties

# From the Fuchsia source tree
_COMPARE_SCRIPT = "build/scripts/compare-build-dirs.sh"

# TODO(fangism): get list of build subdirs to examine from a manifest
_COMPARE_SUBDIRS = [
    "gen/build/bazel/workspace/bazel-out",
]


@wrap_run_steps
def RunSteps(api, props):
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    output_root = checkout.root_dir / "out"

    # Build twice to different output dirs.
    # TODO(fangism): parallelize with futures API
    with api.step.nest("build 1"):
        build_dir_1 = output_root / "build-1"
        api.file.ensure_directory("mkdir", build_dir_1)
        run_build(api, checkout, props.fint_params_path, build_dir_1)

    with api.step.nest("build 2"):
        build_dir_2 = output_root / "build-2"
        api.file.ensure_directory("mkdir", build_dir_2)
        run_build(api, checkout, props.fint_params_path_2, build_dir_2)

    compare_script = checkout.root_dir / _COMPARE_SCRIPT
    for subdir in _COMPARE_SUBDIRS:
        api.step(
            f"compare built artifacts in {subdir}",
            [compare_script, build_dir_1 / subdir, build_dir_2 / subdir],
        )


def run_build(api, checkout, fint_params_path, build_dir):
    """Performs a single build of fuchsia.

    Returns:
      A backup location of the build output dir.
    """
    return api.build.with_options(
        checkout,
        fint_params_path=fint_params_path,
        build_dir=build_dir,
    )


def GenTests(api):
    properties = {
        "manifest": "minimal",
        "project": "integration",
        "remote": "https://fuchsia.googlesource.com/manifest",
        "fint_params_path": "fint_params/core.textproto",
        "fint_params_path_2": "fint_params/core_with_rbe.textproto",
    }

    # Test case for matching builds.
    yield (
        api.buildbucket_util.test("matching_build", tryjob=False)
        + api.properties(**properties)
    )

    # Test case where builds contain differences.
    yield (
        api.buildbucket_util.test("mismatched_builds", tryjob=False, status="FAILURE")
        + api.step_data(
            f"compare built artifacts in {_COMPARE_SUBDIRS[0]}",
            retcode=1,
        )
        + api.properties(**properties)
    )
