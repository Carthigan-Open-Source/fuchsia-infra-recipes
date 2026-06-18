# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for checking lockfile integrity."""

from __future__ import annotations

from PB.recipes.fuchsia.lockfile import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/git",
    "fuchsia/jiri",
    "fuchsia/raw_result",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api, props):
    checkout = api.checkout.with_options(
        manifest=props.manifest,
        remote=props.remote,
        project=props.project,
        fetch_packages=False,
    )

    for lockfile_script in props.lockfile_scripts:
        lockfile_script_path = checkout.root_dir / lockfile_script

        with api.context(cwd=checkout.root_dir):
            api.step(
                f"run {lockfile_script}",
                [lockfile_script_path, "--jiri", api.jiri.jiri],
            )

        # Assumes that the lockfile is in the same Jiri project as the lockfile
        # script.
        with api.context(
            cwd=api.path.cast_to_path(api.path.dirname(lockfile_script_path))
        ):
            diff = api.git.diff().stdout.strip()

        if diff:
            limit = api.buildbucket_util.MAX_SUMMARY_SIZE - 400
            if len(diff) > limit:
                diff = diff[:limit]
                diff += "... (truncated)"
            raise api.step.StepFailure(
                f"Lockfiles are not properly updated. "
                f"Please run {lockfile_script} and resubmit your change. "
                f"Diff:\n\n```\n{diff}\n```"
            )


def GenTests(api):
    default_properties = api.properties(
        project="integration",
        manifest="minimal",
        remote="https://fuchsia.googlesource.com/integration",
        lockfile_scripts=["foo/update-lockfiles.sh", "bar/update-lockfiles.sh"],
    )

    yield (
        api.buildbucket_util.test("diff", status="FAILURE", tryjob=True)
        + default_properties
        + api.step_data(
            "git diff",
            # Generate a long diff to hit the truncation threshold.
            api.raw_io.stream_output_text("+ abcdef\n" * 1000),
        )
    )

    yield (
        api.buildbucket_util.test("no_diff", tryjob=True)
        + default_properties
        + api.step_data(
            "git diff",
            api.raw_io.stream_output_text(""),
        )
        + api.step_data(
            "git diff (2)",
            api.raw_io.stream_output_text(""),
        )
    )
