# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for checks that require a checkout but not a full build."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.infra.metadata import Metadata
from PB.recipes.fuchsia.static_checks import InputProperties

from RECIPE_MODULES.fuchsia import (
    autocorrelator as autocorrelator_module,
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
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
    file as file_module,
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
    file: file_module.API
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
    file: file_module.TEST_API
    git: git_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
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
                api.shac.check(
                    root=checkout.root_dir / project_dir,
                    shac_path=build_results.tool("shac"),
                    runtime_vars={
                        "fuchsia_build_dir": api.path.relpath(
                            build_results.build_dir, checkout.root_dir
                        )
                    },
                    show_repro_cmd=False,
                    # Only emit comments for findings in the triggering repo.
                    emit_comments=(
                        props.emit_gerrit_comments
                        and (
                            project_dir == gerrit_project
                            or (project_dir == "." and gerrit_project == "fuchsia")
                        )
                    ),
                    test_id_prefix=(project_dir + "/" if project_dir != "." else None),
                    all_files=all_files,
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

    yield (api.buildbucket_util.test("default_ci", tryjob=False) + props())

    yield (
        api.buildbucket_util.test("default_cq", tryjob=True)
        + props(additional_shac_project_dirs=["vendor/foo"])
    )

    yield (
        api.buildbucket_util.test("affected_only_cq", tryjob=True)
        + props(
            do_not_rebase_patch=True,
            affected_files_only=True,
            emit_gerrit_comments=True,
        )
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
