# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Ensure supported API levels in a config repo are in sync with fuchsia.git."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.release.api_level_roller import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    checkout as checkout_module,
    gitiles as gitiles_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    file as file_module,
    json as json_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    checkout: checkout_module.API
    context: context_module.API
    file: file_module.API
    gitiles: gitiles_module.API
    jiri: jiri_module.API
    json: json_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    gitiles: gitiles_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties
COMMIT_MESSAGE = """[roll] Synchronize supported API levels"""


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    with api.step.nest("resolve target API levels"):
        file_content = api.gitiles.fetch(
            "fuchsia.googlesource.com",
            "fuchsia",
            "sdk/version_history.json",
        ).decode()
        target_platform_version = api.json.loads(file_content)

    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
        project=props.project,
        # Ignore the build input; we should always check out the manifest
        # repository at HEAD before updating the manifest to reduce the
        # likelihood of merge conflicts.
        build_input=build_pb2.Build.Input(),
        fetch_packages=False,
    )
    project_path = checkout.project_path(props.project)

    api.file.write_json(
        "synchronize supported API levels",
        project_path / props.platform_version_path,
        target_platform_version,
    )
    api.step(
        "initialize CTF manifests",
        [project_path / props.ctf_manifest_generator_path, "--no-dry-run"],
    )
    api.step(
        "generate configs",
        [project_path / props.config_generator_path],
    )
    with api.context(cwd=project_path):
        api.step(
            "update lockfiles",
            [project_path / props.update_lockfiles_path, "--jiri", api.jiri.jiri],
        )

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=project_path,
        commit_message=COMMIT_MESSAGE,
    )
    return api.auto_roller.raw_result(change)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    default_props = api.properties(
        InputProperties(
            project="integration",
            manifest="minimal",
            remote="https://fuchsia.googlesource.com/integration",
            platform_version_path="config/version_history.json",
            config_generator_path="config/generator.sh",
            ctf_manifest_generator_path="fuchsia/ctf/ctf_generate_manifest.py",
            update_lockfiles_path="update-lockfiles.sh",
            roll_options=api.auto_roller.Options(
                remote="https://fuchsia.googlesource.com/integration",
            ),
        )
    )

    default_platform_version = {
        "data": {
            "api_levels": {
                "1": {
                    "phase": "unsupported",
                },
                "2": {
                    "phase": "supported",
                },
                "3": {
                    "phase": "supported",
                },
                "4": {
                    "phase": "in-development",
                },
            }
        }
    }

    yield (
        api.test("roll_and_generate_version_history")
        + api.auto_roller.success()
        + api.gitiles.fetch(
            "resolve target API levels.fetch",
            api.json.dumps(default_platform_version).encode(),
        )
        + default_props
    )
