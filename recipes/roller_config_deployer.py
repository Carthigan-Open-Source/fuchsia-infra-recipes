# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.recipes.fuchsia.roller_config_deployer import InputProperties
from PB.recipe_engine import result
from PB.go.chromium.org.luci.buildbucket.proto import common
from urllib.parse import urlparse

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/buildbucket_util",
    "fuchsia/git_checkout",
    "fuchsia/roller_configurator",
    "recipe_engine/buildbucket",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    integration_checkout_dir, _ = api.git_checkout(
        props.integration_remote, ignore_build_input=True
    )
    repos_json_path = (
        integration_checkout_dir / "infra/config/common/roller_configs/repos.json"
    )
    repos_json_dict = api.file.read_json("read repos list", repos_json_path)
    commit_message = ""
    if api.buildbucket.build.input.HasField("gitiles_commit"):
        host = api.buildbucket.build.input.gitiles_commit.host
        project = api.buildbucket.build.input.gitiles_commit.project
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
        project = parsed_url.path.replace("/", "", 1)
        relative_output_path = repos_json_dict.setdefault(
            repo, api.path.join(host, project.replace("/", "-"), "rollers.json")
        )
        if not api.path.exists(path_to_roller_config):
            api.file.remove("delete roller config", relative_output_path)
            del repos_json_dict[repo]
            continue
        resolve_roller_config(
            api, integration_checkout_dir, relative_output_path, path_to_roller_config
        )

    api.file.write_json("write repos list", repos_json_path, repos_json_dict, indent=2)
    # Run gen.sh to update the list of builders
    api.step("regen starlark", [integration_checkout_dir / "infra/config/gen.sh"])
    gerrit_change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=integration_checkout_dir,
        commit_message=commit_message,
    )
    return api.auto_roller.raw_result(gerrit_change)


def resolve_roller_config(
    api, integration_checkout_dir, relative_output_path, path_to_roller_config
):
    """Resolve roller config textproto"""

    # Run roller-configurator resolve to get JSON output
    absolute_output_path = (
        integration_checkout_dir
        / "infra/config/common/roller_configs"
        / relative_output_path
    )
    api.file.ensure_directory("ensure output directory", absolute_output_path.parent)
    api.roller_configurator.resolve(absolute_output_path, path_to_roller_config)


def GenTests(api):
    input_properties = InputProperties(
        integration_remote="https://fuchsia.googlesource.com/integration",
        roll_options=api.auto_roller.Options(
            remote="https://fuchsia.googlesource.com/integration"
        ),
    )

    yield api.buildbucket_util.test(
        "path_in_repos",
        project="fuchsia",
        git_repo="https://fuchsia.googlesource.com/fuchsia",
    ) + api.properties(input_properties) + api.auto_roller.success() + api.step_data(
        "read repos list",
        api.file.read_json({"https://fuchsia.googlesource.com/fuchsia": "/fuchsia"}),
    ) + api.path.exists(
        api.path.start_dir.joinpath("fuchsia-fuchsia", "rollers.textproto")
    )

    yield api.buildbucket_util.test(
        "path_not_in_repos",
        project="fuchsia",
        git_repo="https://fuchsia.googlesource.com/fuchsia",
    ) + api.properties(input_properties) + api.auto_roller.success() + api.step_data(
        "read repos list", api.file.read_json({})
    ) + api.path.exists(
        api.path.start_dir.joinpath("fuchsia-fuchsia", "rollers.textproto")
    )

    yield api.buildbucket_util.test(
        "rollers_textproto_file_not_found",
        project="fuchsia",
        git_repo="https://fuchsia.googlesource.com/fuchsia",
    ) + api.properties(input_properties) + api.step_data(
        "read repos list",
        api.file.read_json({"https://fuchsia.googlesource.com/fuchsia": "/fuchsia"}),
    ) + api.auto_roller.success()

    yield api.test(
        "no_input_gitiles_commit_present",
    ) + api.properties(input_properties) + api.step_data(
        "read repos list",
        api.file.read_json(
            {
                "https://fuchsia.googlesource.com/boards/emac": "fuchsia.googlesource.com/boards-emac/rollers.json"
            }
        ),
    ) + api.path.exists(
        api.path.start_dir.joinpath("fuchsia-boards-emac", "rollers.textproto")
    ) + api.auto_roller.success()

    yield api.test(
        "no_input_gitiles_commit_present_and_no_rollers_textproto_file_present",
    ) + api.properties(input_properties) + api.step_data(
        "read repos list",
        api.file.read_json(
            {
                "https://fuchsia.googlesource.com/boards/emac": "fuchsia.googlesource.com/boards-emac/rollers.json"
            }
        ),
    ) + api.auto_roller.success()
