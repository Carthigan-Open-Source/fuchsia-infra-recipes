# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for checks that require a checkout but not a full build."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.infra.metadata import Metadata
from PB.recipes.fuchsia.static_checks import InputProperties

from RECIPE_MODULES.fuchsia import (
    autocorrelator as autocorrelator_module,
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    gerrit as gerrit_module,
    git as git_module,
    raw_result as raw_result_module,
    reported_step as reported_step_module,
    shac as shac_module,
    utils as utils_module,
)
from RECIPE_MODULES.fuchsia.checkout.api import FuchsiaCheckoutResults
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.fuchsia.utils import pluralize
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    cv as cv_module,
    file as file_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    proto as proto_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    autocorrelator: autocorrelator_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    checkout: checkout_module.API
    context: context_module.API
    cv: cv_module.API
    file: file_module.API
    gerrit: gerrit_module.API
    path: path_module.API
    proto: proto_module.API
    raw_result: raw_result_module.API
    reported_step: reported_step_module.API
    shac: shac_module.API
    step: step_module.API
    utils: utils_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cv: cv_module.TEST_API
    file: file_module.TEST_API
    git: git_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    if api.cv.active and (changes := api.buildbucket.build.input.gerrit_changes):
        commit_message = api.gerrit.get_commit_message(
            "get commit message",
            changes[0].change,
        )
        # Disallow reusing earlier builds for submitting runs (FULL_RUN /
        # CQ_MODE_MEGA_FULL_RUN) on [bazel_migration] CLs so they always run
        # against the latest tree and catch conflicts with recently landed
        # changes before submission (https://fxbug.dev/585393210).
        if commit_message.startswith("[bazel_migration]"):
            api.cv.allow_reuse_for(
                api.cv.DRY_RUN,
                api.cv.NEW_PATCHSET_RUN,
                "CQ_MODE_MEGA_DRY_RUN",
            )

    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
        use_incremental_cache=props.incremental_build,
        rebase_patch=not props.do_not_rebase_patch,
    )

    gerrit_project = None
    if changes := api.buildbucket.build.input.gerrit_changes:
        gerrit_project = changes[0].project

    with api.autocorrelator.context(ci_base_commit=checkout.integration_base_revision):
        build_results = api.build.with_options(
            checkout=checkout,
            fint_params_path=props.fint_params_path,
            incremental=props.incremental_build,
        )
        assert build_results is not None
        with api.context(cwd=checkout.root_dir):
            check_metadata(api, checkout)
        project_dirs = ["."] + list(props.additional_shac_project_dirs)
        all_files = not props.affected_files_only
        for project_dir in project_dirs:
            step_name = "run shac checks"
            if project_dir != ".":
                step_name += f" in {project_dir}"
            with (
                api.step.nest(step_name),
                api.context(
                    # Checks in sub-repos depend on the $FUCHSIA_DIR env var to
                    # resolve the fuchsia checkout root so it can be passed through
                    # the filesystem sandbox, which would normally prevent checks in
                    # one repository from accessing files in parent directories.
                    env={"FUCHSIA_DIR": checkout.root_dir}
                ),
            ):
                is_triggering_repo = project_dir == gerrit_project or (
                    project_dir == "." and gerrit_project == "fuchsia"
                )
                api.shac.check(
                    root=checkout.root_dir / project_dir,
                    shac_path=build_results.tool("shac"),
                    runtime_vars={
                        "fuchsia_build_dir": api.path.relpath(
                            build_results.build_dir, checkout.root_dir
                        )
                    },
                    show_repro_cmd=False,
                    # Only emit comments and scope the diff base for the
                    # triggering repo. Non-triggering repos are untouched at an
                    # already-submitted commit (or patched via Depends-on),
                    # where auto-detection handles them correctly while
                    # --diff-base=HEAD~1 would check an unrelated submitted
                    # commit.
                    emit_comments=props.emit_gerrit_comments and is_triggering_repo,
                    test_id_prefix=(project_dir + "/" if project_dir != "." else None),
                    all_files=all_files,
                    diff_base=(
                        "HEAD~1" if (not all_files and is_triggering_repo) else None
                    ),
                )


def check_metadata(api: DEPS, checkout: FuchsiaCheckoutResults) -> None:
    """Check the validity of METADATA.textproto files.

    Raises:
        StepFailure: One of more errors found in METADATA.textproto files.
    """
    with api.step.nest("check metadata validity"):
        if api.buildbucket_util.is_tryjob:
            files = checkout.changed_files(base=None)
        else:
            files = checkout.list_files(
                file="*METADATA.textproto*",
            )
        files = [str(api.path.relpath(f, checkout.root_dir)) for f in files]
        files = [
            f
            for f in files
            if f.endswith("METADATA.textproto") and "third_party" not in f
        ]

        malformed_files = []
        for f in files:
            # read_text expects an absolute path.
            txt = api.file.read_text(
                f"read {f}",
                checkout.root_dir / f,
            )
            try:
                api.proto.decode(txt, Metadata, api.proto.TEXTPB)
            except Exception:
                malformed_files.append(f)

        if malformed_files:
            format_step = api.step.empty("METADATA.textproto")
            format_step.presentation.status = api.step.FAILURE

            header = f"{pluralize('file', len(malformed_files))} not formatted: \n"
            error_lines = [header] + [
                f"- {api.path.relpath(f, checkout.root_dir)}" for f in malformed_files
            ]

            api.reported_step.upload("metadata_validity", format_step)
            raise api.step.StepFailure(
                api.buildbucket_util.summary_message(
                    "\n".join(error_lines), "(truncated)"
                )
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def props(**kwargs: Any) -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                manifest="fuchsia",
                remote="https://fuchsia.googlesource.com/integration",
                fint_params_path="specs/static-checks.textproto",
                incremental_build=True,
                **kwargs,
            )
        )

    def gerrit_commit_message(message: str) -> recipe_test_api.TestData:
        return api.step_data(
            "get commit message",
            api.json.output(
                {
                    "current_revision": "abc12345",
                    "revisions": {
                        "abc12345": {
                            "commit": {
                                "message": message,
                            }
                        }
                    },
                }
            ),
        )

    yield (api.buildbucket_util.test("default_ci", tryjob=False) + props())

    yield (
        api.buildbucket_util.test("default_cq", tryjob=True)
        + props(additional_shac_project_dirs=["vendor/foo"])
        + api.post_check(
            post_process.StepCommandDoesNotContain,
            "run shac checks.shac check",
            ["--diff-base=HEAD~1"],
        )
        + api.post_check(
            post_process.StepCommandDoesNotContain,
            "run shac checks in vendor/foo.shac check",
            ["--diff-base=HEAD~1"],
        )
    )

    yield (
        api.buildbucket_util.test("affected_only_cq", tryjob=True)
        + props(
            additional_shac_project_dirs=["vendor/foo"],
            do_not_rebase_patch=True,
            affected_files_only=True,
            emit_gerrit_comments=True,
        )
        + api.post_check(
            post_process.StepCommandContains,
            "run shac checks.shac check",
            ["--diff-base=HEAD~1"],
        )
        + api.post_check(
            post_process.StepCommandDoesNotContain,
            "run shac checks in vendor/foo.shac check",
            ["--diff-base=HEAD~1"],
        )
    )

    yield (
        api.buildbucket_util.test(
            "affected_only_subrepo_cq", repo="vendor/foo", tryjob=True
        )
        + props(
            additional_shac_project_dirs=["vendor/foo"],
            do_not_rebase_patch=True,
            affected_files_only=True,
            emit_gerrit_comments=True,
        )
        + api.post_check(
            post_process.StepCommandDoesNotContain,
            "run shac checks.shac check",
            ["--diff-base=HEAD~1"],
        )
        + api.post_check(
            post_process.StepCommandContains,
            "run shac checks in vendor/foo.shac check",
            ["--diff-base=HEAD~1"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "failed_metadata_textproto_check", tryjob=True, status="FAILURE"
        )
        + props()
        # TODO(olivernewman): This step name is referring to the step that seeds
        # the cache.  This is confusing as this step should be able to have its
        # own step that isn't referring to a different step.
        + api.git.get_changed_files(
            "build.get changed files.git diff-tree",
            ["bar/METADATA.textproto"],
        )
        + api.step_data(
            "check metadata validity.read fuchsia/bar/METADATA.textproto",
            api.file.read_text("malformed proto"),
        )
    )

    yield (
        api.buildbucket_util.test("bazel_migration_dry_run", tryjob=True)
        + props()
        + api.cv(run_mode=api.cv.DRY_RUN)
        + gerrit_commit_message("[bazel_migration] Migrate foo to bazel\n")
        + api.post_check(
            lambda check, steps: check(
                post_process.GetBuildProperties(steps)
                .get("$recipe_engine/cv/output", {})
                .get("reusability", {})
                .get("modeAllowlist")
                == [
                    api.cv.DRY_RUN,
                    api.cv.NEW_PATCHSET_RUN,
                    "CQ_MODE_MEGA_DRY_RUN",
                ]
            )
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("standard_cl_dry_run", tryjob=True)
        + props()
        + api.cv(run_mode=api.cv.DRY_RUN)
        + gerrit_commit_message("Normal CL without migration tag\n")
        + api.post_check(
            lambda check, steps: check(
                "$recipe_engine/cv/output" not in post_process.GetBuildProperties(steps)
            )
        )
        + api.post_process(post_process.DropExpectation)
    )
