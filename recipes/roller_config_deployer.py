# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlparse

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.roller_config_deployer import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
    roller_configurator as roller_configurator_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    buildbucket: buildbucket_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    roller_configurator: roller_configurator_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket: buildbucket_module.TEST_API
    file: file_module.TEST_API
    path: path_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    integration_checkout_dir, _ = api.git_checkout(
        props.integration_remote, ignore_build_input=True
    )
    repos_json_path = (
        integration_checkout_dir / "infra/config/common/roller_configs/repos.json"
    )
    repos_json_dict = api.file.read_json("read repos list", repos_json_path)
    commit_message = ""
    # Fetch an unmodified buildbucket Build proto. This is necessary because
    # recipe_wrapper adds a gitiles_commit to the build input if one is not
    # present.
    raw_build = api.buildbucket.get(api.buildbucket.build.id)
    if raw_build.input.HasField("gitiles_commit"):
        host = raw_build.input.gitiles_commit.host
        project = raw_build.input.gitiles_commit.project
        repo = "https://" + host + "/" + project
        repos_to_process = [repo]
        commit_message = f"Deploy roller configs for {repo}"
    else:
        # When triggered without a gitiles_commit, iterate over all registered
        # repositories to check if they need to be updated. This is a useful feature
        # for retrying failed deployments.
        repos_to_process = list(repos_json_dict)
        commit_message = "Deploy roller config"

    for repo in repos_to_process:
        triggering_repo_dir, _ = api.git_checkout(repo)
        path_to_roller_config = triggering_repo_dir / "rollers.textproto"
        parsed_url = urlparse(repo)
        host = parsed_url.hostname
        assert host is not None
        project = parsed_url.path.replace("/", "", 1)
        relative_output_path = repos_json_dict.setdefault(
            repo, api.path.join(host, project.replace("/", "-"), "rollers.json")
        )
        absolute_output_path = (
            integration_checkout_dir
            / "infra/config/common/roller_configs"
            / relative_output_path
        )
        if not api.path.exists(path_to_roller_config):
            api.file.remove("delete roller config", absolute_output_path)
            del repos_json_dict[repo]
            continue
        # Run roller-configurator resolve to get JSON output
        api.file.ensure_directory(
            "ensure output directory", absolute_output_path.parent
        )
        api.roller_configurator.resolve(absolute_output_path, path_to_roller_config)

    api.file.write_json("write repos list", repos_json_path, repos_json_dict, indent=2)
    # Run gen.sh to update the list of builders
    api.step("regen starlark", [integration_checkout_dir / "infra/config/gen.sh"])
    gerrit_change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=integration_checkout_dir,
        commit_message=commit_message,
    )
    return api.auto_roller.raw_result(gerrit_change)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    input_properties = InputProperties(
        integration_remote="https://fuchsia.googlesource.com/integration",
        roll_options=api.auto_roller.Options(
            remote="https://fuchsia.googlesource.com/integration"
        ),
    )

    yield (
        api.test("path_in_repos")
        + api.properties(input_properties)
        + api.auto_roller.success()
        + api.step_data(
            "read repos list",
            api.file.read_json(
                {"https://fuchsia.googlesource.com/fuchsia": "/fuchsia"}
            ),
        )
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-fuchsia", "rollers.textproto")
        )
        + api.buildbucket.simulated_get(
            build_pb2.Build(
                input=build_pb2.Build.Input(
                    gitiles_commit=common_pb2.GitilesCommit(
                        host="fuchsia.googlesource.com",
                        project="fuchsia",
                    )
                )
            )
        )
    )

    yield (
        api.test("path_not_in_repos")
        + api.properties(input_properties)
        + api.auto_roller.success()
        + api.step_data("read repos list", api.file.read_json({}))
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-fuchsia", "rollers.textproto")
        )
        + api.buildbucket.simulated_get(
            build_pb2.Build(
                input=build_pb2.Build.Input(
                    gitiles_commit=common_pb2.GitilesCommit(
                        host="fuchsia.googlesource.com",
                        project="fuchsia",
                    )
                )
            )
        )
    )

    yield (
        api.test("rollers_textproto_file_not_found")
        + api.properties(input_properties)
        + api.step_data(
            "read repos list",
            api.file.read_json(
                {"https://fuchsia.googlesource.com/fuchsia": "/fuchsia"}
            ),
        )
        + api.auto_roller.success()
        + api.buildbucket.simulated_get(
            build_pb2.Build(
                input=build_pb2.Build.Input(
                    gitiles_commit=common_pb2.GitilesCommit(
                        host="fuchsia.googlesource.com",
                        project="fuchsia",
                    )
                )
            )
        )
    )

    yield (
        api.test("no_input_gitiles_commit_present")
        + api.properties(input_properties)
        + api.step_data(
            "read repos list",
            api.file.read_json(
                {
                    "https://fuchsia.googlesource.com/boards/emac": "fuchsia.googlesource.com/boards-emac/rollers.json"
                }
            ),
        )
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-boards-emac", "rollers.textproto")
        )
        + api.auto_roller.success()
    )

    yield (
        api.test(
            "no_input_gitiles_commit_present_and_no_rollers_textproto_file_present"
        )
        + api.properties(input_properties)
        + api.step_data(
            "read repos list",
            api.file.read_json(
                {
                    "https://fuchsia.googlesource.com/boards/emac": "fuchsia.googlesource.com/boards-emac/rollers.json"
                }
            ),
        )
        + api.auto_roller.success()
    )
