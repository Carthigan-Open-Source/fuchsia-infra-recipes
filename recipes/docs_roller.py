# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for generating docs."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import cast

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.docs_roller import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.build.api import GNResults
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    build: build_module.API
    checkout: checkout_module.API
    cipd: cipd_module.API
    context: context_module.API
    json: json_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

COMMIT_MESSAGE = """\
[gndoc] Update GN build arguments documentation

"""


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    gndoc_path = api.cipd.ensure_tool("fuchsia/tools/gndoc/${platform}", "latest")

    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )
    docs_dir = checkout.root_dir.joinpath("docs", "gen")

    gn_args_files = []

    # Generate a GN args JSON file for each build target.
    for target_arch, fint_params_path in sorted(props.fint_params_paths.items()):
        with api.step.nest(target_arch) as presentation:
            gn_results = api.build.gen(
                checkout,
                fint_params_path,
                presentation=presentation,
                # The default release version GN arg variable uses the
                # Buildbucket ID, which causes unnecessary thrashing if included
                # in the docs.
                set_default_release_version=False,
            )
            with api.context(cwd=checkout.root_dir):
                gn_args_file = gn_args_json(
                    "gn args --list", api, gn_results, gn_results.build_dir
                )
            # Add targets to final gndoc command
            gn_args_files.append(gn_args_file)

    with api.step.nest("gndoc"), api.context(cwd=checkout.root_dir):
        gndoc(api, gndoc_path, gn_args_files, out_file=docs_dir / "build_arguments.md")

    change = api.auto_roller.attempt_roll(
        api.auto_roller.Options(
            remote="https://fuchsia.googlesource.com/fuchsia",
        ),
        repo_dir=checkout.root_dir,
        commit_message=COMMIT_MESSAGE,
    )

    return api.auto_roller.raw_result(change)


def gn_args_json(
    step_name: str,
    api: DEPS,
    gn_results: GNResults,
    build_dir: config_types.Path,
) -> config_types.Path:
    """Return a path to a JSON file containing the GN args."""
    cmd = [gn_results.tool("gn"), "args", build_dir, "--list", "--json"]

    path = api.path.mkstemp("gn-args-json")
    api.step(
        step_name,
        cmd,
        # The recipe doesn't really need to parse the JSON itself, but using
        # api.json instead of api.raw_io is an easy way to make the JSON
        # contents available in the logs for the step.
        stdout=api.json.output(leak_to=path),
        step_test_data=lambda: cast(
            recipe_test_api.RecipeTestApi, api.json.test_api
        ).output_stream({}),
    )
    return path


def gndoc(
    api: DEPS,
    gndoc_path: config_types.Path,
    args_files: Sequence[config_types.Path],
    out_file: config_types.Path,
) -> None:
    gndoc_cmd = [
        gndoc_path,
        "-key",
        "target_cpu",
        "-out",
        out_file,
    ]
    for p in args_files:
        gndoc_cmd.extend(["-in", p])

    api.step("gndoc", gndoc_cmd)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test("basic")
        + api.properties(
            InputProperties(
                manifest="fuchsia",
                remote="https://fuchsia.googlesource.com/fuchsia",
                fint_params_paths={
                    "arm64": "fint_params/docs-roller-arm64.textproto",
                    "x64": "fint_params/docs-roller-x64.textproto",
                },
            )
        )
        + api.auto_roller.success()
    )
