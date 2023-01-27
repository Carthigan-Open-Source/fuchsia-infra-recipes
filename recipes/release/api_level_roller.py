# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Ensure supported API levels in a config repo are in sync with fuchsia.git."""

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.recipes.fuchsia.release.api_level_roller import InputProperties

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/checkout",
    "fuchsia/gitiles",
    "fuchsia/jiri",
    "fuchsia/status_check",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties
COMMIT_MESSAGE = """[roll] Synchronize supported API levels"""


def RunSteps(api, props):
    with api.step.nest("resolve target API levels"):
        file_content = api.gitiles.fetch(
            "fuchsia.googlesource.com",
            "fuchsia",
            "build/config/fuchsia/platform_version.json",
        ).decode()
        target_platform_version = api.json.loads(file_content)

    checkout_dir = api.checkout.with_options(
        manifest=props.manifest,
        remote=props.remote,
        project=props.project,
        # Ignore the build input; we should always check out the manifest
        # repository at HEAD before updating the manifest to reduce the
        # likelihood of merge conflicts.
        build_input=build_pb2.Build.Input(),
        fetch_packages=False,
        use_lock_file=True,
    )

    with api.context(cwd=checkout_dir):
        project_json = api.jiri.project(
            projects=[props.project],
            test_data=[{"path": str(checkout_dir.join(props.project))}],
        ).json.output[0]
        project_dir = api.path.abs_to_path(project_json["path"])

    current_platform_version = api.file.read_json(
        "resolve current API levels",
        project_dir.join(props.platform_version_path),
    )
    if current_platform_version == target_platform_version:
        api.step.empty(
            "nothing to roll",
            step_text="supported API levels up-to-date",
        )
        return api.auto_roller.nothing_to_roll()

    api.file.write_json(
        "synchronize supported API levels",
        project_dir.join(props.platform_version_path),
        target_platform_version,
    )
    api.step(
        "generate configs",
        [project_dir.join(props.config_generator_path)],
    )

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=project_dir,
        commit_message=COMMIT_MESSAGE,
    )
    return api.auto_roller.raw_result(change)


def GenTests(api):
    default_props = api.properties(
        project="integration",
        manifest="minimal",
        remote="https://fuchsia.googlesource.com/integration",
        platform_version_path="config/platform_version.json",
        config_generator_path="config/generator.sh",
        roll_options=api.auto_roller.Options(
            remote="https://fuchsia.googlesource.com/integration",
        ),
    )

    default_platform_version = (
        {
            "in_development_api_level": 3,
            "supported_fuchsia_api_levels": [1, 2],
        },
    )
    yield api.status_check.test("nothing_to_roll") + api.gitiles.fetch(
        "resolve target API levels.fetch",
        api.json.dumps(default_platform_version),
    ) + api.step_data(
        "resolve current API levels",
        api.file.read_json(default_platform_version),
    ) + default_props

    yield api.status_check.test("roll") + api.auto_roller.success() + api.gitiles.fetch(
        "resolve target API levels.fetch",
        api.json.dumps(default_platform_version),
    ) + api.step_data(
        "resolve current API levels",
        api.file.read_json(
            {
                "in_development_api_level": 4,
                "supported_fuchsia_api_levels": [1, 2, 3],
            },
        ),
    ) + default_props
