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
        use_lock_file=True,
    )
    project_path = checkout.project_path(props.project)
    ctf_files_path = project_path / "fuchsia" / "ctf"

    current_platform_version = api.file.read_json(
        "resolve current API levels",
        project_path.join(props.platform_version_path),
    )

    # Ensure that only the relevant CTF manifests exist.
    present_files = [
        api.path.basename(path)
        for path in api.file.glob_paths(
            "find CTF releases",
            ctf_files_path,
            "*",
        )
    ]

    supported_levels = [
        str(key)
        for key, value in target_platform_version["data"]["api_levels"].items()
        if value["status"] == "supported"
    ]
    files_to_delete = [
        path
        for path in present_files
        if api.path.basename(path).strip("f") not in supported_levels
    ]
    files_to_create = [
        f"f{level}" for level in supported_levels if f"f{level}" not in present_files
    ]

    if (
        current_platform_version == target_platform_version
        and not files_to_delete
        and not files_to_create
    ):
        api.step.empty(
            "nothing to roll",
            step_text="supported API levels up-to-date",
        )
        return api.auto_roller.nothing_to_roll()

    api.file.write_json(
        "synchronize supported API levels",
        project_path.join(props.platform_version_path),
        target_platform_version,
    )
    api.step(
        "generate configs",
        [project_path.join(props.config_generator_path)],
    )

    api.file.ensure_directory("ensure ctf directory exists", ctf_files_path)

    if files_to_delete:
        with api.step.nest("delete CTF manifests for unsupported API levels"):
            for name in files_to_delete:
                api.file.remove(f"remove {name}", ctf_files_path.join(name))
    if files_to_create:
        with api.step.nest("create missing CTF manifests for supported API levels"):
            for name in files_to_create:
                api.file.write_raw(f"write {name}", ctf_files_path.join(name), b"")

    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=project_path,
        commit_message=COMMIT_MESSAGE,
    )
    return api.auto_roller.raw_result(change)


def GenTests(api):
    default_props = api.properties(
        project="integration",
        manifest="minimal",
        remote="https://fuchsia.googlesource.com/integration",
        platform_version_path="config/version_history.json",
        config_generator_path="config/generator.sh",
        roll_options=api.auto_roller.Options(
            remote="https://fuchsia.googlesource.com/integration",
        ),
    )

    default_platform_version = {
        "data": {
            "api_levels": {
                "1": {
                    "status": "unsupported",
                },
                "2": {
                    "status": "supported",
                },
                "3": {
                    "status": "supported",
                },
                "4": {
                    "status": "in-development",
                },
            }
        }
    }
    yield api.test("nothing_to_roll") + api.gitiles.fetch(
        "resolve target API levels.fetch",
        api.json.dumps(default_platform_version).encode(),
    ) + api.step_data(
        "resolve current API levels",
        api.file.read_json(default_platform_version),
    ) + api.step_data(
        "find CTF releases",
        api.file.glob_paths(
            [
                "f2",
                "f3",
            ]
        ),
    ) + default_props

    yield api.test(
        "roll_version_history"
    ) + api.auto_roller.success() + api.gitiles.fetch(
        "resolve target API levels.fetch",
        api.json.dumps(default_platform_version).encode(),
    ) + api.step_data(
        "resolve current API levels",
        api.file.read_json(
            {
                "data": {
                    "api_levels": {
                        "1": {
                            "status": "unsupported",
                        },
                        "2": {
                            "status": "unsupported",
                        },
                        "3": {
                            "status": "supported",
                        },
                        "4": {
                            "status": "supported",
                        },
                        "5": {
                            "status": "in-development",
                        },
                    }
                }
            }
        ),
    ) + api.step_data(
        "find CTF releases",
        api.file.glob_paths(
            [
                "f2",
                "f3",
            ]
        ),
    ) + default_props

    yield api.test("roll_deletion") + api.auto_roller.success() + api.gitiles.fetch(
        "resolve target API levels.fetch",
        api.json.dumps(default_platform_version).encode(),
    ) + api.step_data(
        "resolve current API levels",
        api.file.read_json(default_platform_version),
    ) + api.step_data(
        "find CTF releases",
        api.file.glob_paths(
            [
                "f1",
                "f2",
                "f3",
            ]
        ),
    ) + default_props

    yield api.test("roll_creation") + api.auto_roller.success() + api.gitiles.fetch(
        "resolve target API levels.fetch",
        api.json.dumps(default_platform_version).encode(),
    ) + api.step_data(
        "resolve current API levels",
        api.file.read_json(default_platform_version),
    ) + api.step_data(
        "find CTF releases",
        api.file.glob_paths(
            [
                "f2",
            ]
        ),
    ) + default_props
