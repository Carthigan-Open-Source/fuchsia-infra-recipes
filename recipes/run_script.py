# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for running a specified script from a given repo."""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.run_script import InputProperties, ScriptConfig

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    build as build_module,
    checkout as checkout_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
    repo as repo_module,
    sso as sso_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    context as context_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    resultdb as resultdb_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    cipd: cipd_module.API
    context: context_module.API
    file: file_module.API
    git_checkout: git_checkout_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    repo: repo_module.API
    resultdb: resultdb_module.API
    sso: sso_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket: buildbucket_module.TEST_API
    file: file_module.TEST_API
    properties: properties_module.TEST_API
    repo: repo_module.TEST_API


PROPERTIES = InputProperties

# The env var where scripts can write a file containing the
# commit message they'd like to use with the roll.
COMMIT_MESSAGE_FILE_ENV = "COMMIT_MESSAGE_FILE"

# Default cap on script execution for roller builders when
# `ScriptConfig.timeout_secs` is unset, so raising Buildbucket's
# `execution_timeout` for slow dependent trybots cannot let a hung script run
# for hours.
ROLLER_SCRIPT_TIMEOUT = datetime.timedelta(minutes=90)


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    checkout_dir = api.path.start_dir / "checkout"
    if props.checkout_with_repo:
        assert not props.shallow_checkout, (
            "shallow checkouts are not supported for repo"
        )
        # For repo checkouts, Git must be configured to rewrite SSO URLs to
        # HTTPS.
        if props.remote.startswith("sso://"):
            api.sso.configure_insteadof(props.remote)
        api.repo.checkout_from_build_input(
            props.remote,
            path=checkout_dir,
            fallback_ref=props.fallback_ref,
        )
    elif props.jiri_manifest:
        assert not props.shallow_checkout, (
            "shallow checkouts are not supported for Jiri"
        )
        if props.fint_params_path:
            checkout = api.checkout.fuchsia_with_options(
                path=checkout_dir,
                manifest=props.jiri_manifest,
                remote=props.remote,
                project=props.jiri_project,
            )
            api.build.with_options(
                checkout=checkout, fint_params_path=props.fint_params_path
            )
        else:
            api.checkout.with_options(
                path=checkout_dir,
                manifest=props.jiri_manifest,
                remote=props.remote,
                project=props.jiri_project,
            )
    else:
        api.git_checkout(
            repo=props.remote,
            path=checkout_dir,
            fallback_ref=props.fallback_ref,
            depth=1 if props.shallow_checkout else None,
            cache=not props.shallow_checkout,
        )

    tempdir = api.path.mkdtemp()
    commit_msg_file = tempdir / "commit_message.txt"
    env = {COMMIT_MESSAGE_FILE_ENV: str(commit_msg_file)}
    with api.context(cwd=checkout_dir, env=env):
        script_configs = []
        if props.script_configs:
            script_configs = props.script_configs

        for script_config in script_configs:
            process_script(api, script_config, props, checkout_dir)

        if props.attempt_roll:
            commit_message = ""
            api.path.mock_add_paths(commit_msg_file)
            if api.path.exists(commit_msg_file):
                commit_message = api.file.read_text(
                    "read commit message file", commit_msg_file
                )
            # If the commit message file does not exist or is empty,
            # use default commit message.
            if not commit_message:
                commit_message = (
                    f'Run "{",".join([config.script for config in script_configs])}"'
                )
            repo_dir = checkout_dir
            if props.roll_dir:
                repo_dir = repo_dir / props.roll_dir
            change = api.auto_roller.attempt_roll(
                props.roll_options,
                repo_dir=repo_dir,
                commit_message=commit_message,
            )
            return api.auto_roller.raw_result(change)


def process_script(
    api: DEPS,
    script_config: ScriptConfig,
    props: InputProperties,
    checkout_dir: config_types.Path,
) -> None:
    cmd: list[str | config_types.Path] = [checkout_dir / script_config.script]

    cmd.extend(script_config.script_args)
    if props.extra_downstream_tests:
        # We use --extra-tests to send extra downstream tests to the targeted
        # script (e.g., test.sh in mosscap). This is a specialized use case
        # because it doesn't generalize to most uses of run_script.py. In the
        # future we should consider moving this to a separate recipe.
        cmd.extend(["--extra-tests", ",".join(props.extra_downstream_tests)])

    cipd_yaml_manifest: config_types.Path | None = None
    if script_config.upload_to_cipd:
        # Script must emit a newline-separated txt file of CIPD yaml paths,
        # e.g. "/path/to/foo.yaml\n/path/to/bar.yaml" relative to the
        # working dir i.e. the checkout dir.
        assert api.buildbucket.build.input.gitiles_commit.project, (
            "we should only be uploading in CI"
        )
        cipd_yaml_manifest = api.path.mkstemp("cipd_manifest")
        cmd += ["--cipd-yaml-manifest", cipd_yaml_manifest]

    script_timeout: datetime.timedelta | None = None
    if script_config.timeout_secs:
        script_timeout = datetime.timedelta(seconds=script_config.timeout_secs)
    elif props.attempt_roll:
        script_timeout = ROLLER_SCRIPT_TIMEOUT

    api.step(
        f"run {script_config.script}",
        api.resultdb.wrap(cmd, require_build_inv=False),
        timeout=script_timeout,
    )

    if cipd_yaml_manifest is not None:
        upload_to_cipd(
            api,
            checkout_dir,
            cipd_yaml_manifest,
            set_repo_tags=props.set_repo_tags,
            use_json_cipd_yaml_manifest=props.use_json_cipd_yaml_manifest,
        )


def upload_to_cipd(
    api: DEPS,
    checkout_dir: config_types.Path,
    cipd_yaml_manifest: config_types.Path,
    set_repo_tags: bool = False,
    use_json_cipd_yaml_manifest: bool = False,
) -> None:
    """Upload package(s) to CIPD from the script-generated CIPD .yaml manifest.

    Args:
        cipd_yaml_manifest (Path): Path to CIPD .yaml manifest.
        set_repo_tags (bool): If True, set CIPD tags based on a repo snapshot.
          Otherwise, set CIPD tags based on the input gitiles commit.
        use_json_cipd_yaml_manifest (bool): If True, read the script-generated
          CIPD .yaml manifest as JSON.
    """
    cipd_yaml_metadata: list[dict[str, Any]]
    if use_json_cipd_yaml_manifest:
        # The modern JSON format is an array of objects each describing a path
        # to a CIPD yaml file and optionally, additional refs and/or tags to
        # attach.
        cipd_yaml_metadata = api.file.read_json(
            "read CIPD yaml manifest JSON",
            cipd_yaml_manifest,
            test_data=[
                {
                    "path": "path/to/foo.yaml",
                },
                {
                    "path": "path/to/bar.yaml",
                    "refs": ["stable"],
                    "tags": {"git_revision": "abc"},
                },
            ],
        )
    else:
        # The deprecated format is a newline-separated file of paths to CIPD
        # yaml files. It does not support additional refs and/or tags.
        cipd_yaml_paths = (
            api.file.read_text(
                "read CIPD yaml manifest",
                cipd_yaml_manifest,
                test_data="path/to/foo.yaml\npath/to/bar.yaml\n",
            )
            .rstrip()
            .split("\n")
        )
        # Convert to modern JSON format without refs or tags.
        cipd_yaml_metadata = [{"path": path} for path in cipd_yaml_paths]
    if set_repo_tags:
        tags = {
            # Replace any slash characters in a project's name, as they are not
            # allowed in CIPD tag keys.
            project.replace("/", "_"): revision
            for project, revision in api.repo.snapshot(
                "repo snapshot", path=checkout_dir
            ).items()
        }
    else:
        tags = {"git_revision": api.buildbucket.build.input.gitiles_commit.id}
    for metadata in cipd_yaml_metadata:
        # Attach any additional tags and/or refs specified for each package.
        final_tags = dict(tags)
        final_tags.update(metadata.get("tags", {}))
        api.cipd.create_from_yaml(
            checkout_dir / metadata["path"],
            refs=["latest"] + metadata.get("refs", []),
            tags=final_tags,
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    remote = "https://fuchsia.googlesource.com/foo"
    sso_remote = "sso://fuchsia/foo"

    yield (
        api.test("ci_with_jiri")
        + api.properties(
            InputProperties(
                script_configs=[
                    {
                        "script": "run-tests.sh",
                        "upload_to_cipd": True,
                    }
                ],
                remote=remote,
                jiri_manifest="manifest.xml",
                jiri_project="manifest",
            )
        )
        + api.buildbucket.ci_build(git_repo=remote)
    )

    yield (
        api.test("ci_with_repo")
        + api.properties(
            InputProperties(
                script_configs=[
                    {
                        "script": "run-tests.sh",
                        "upload_to_cipd": True,
                    }
                ],
                remote=remote,
                checkout_with_repo=True,
                set_repo_tags=True,
                extra_downstream_tests=["foo", "bar"],
            )
        )
        + api.buildbucket.ci_build(git_repo=remote)
        + api.repo.snapshot("repo snapshot", ["project/a", "project/b"])
    )

    yield (
        api.test("sso")
        + api.properties(
            InputProperties(
                script_configs=[
                    {
                        "script": "run-tests.py",
                        "script_args": ["-flag", "val"],
                        "upload_to_cipd": False,
                    },
                    {
                        "script": "run-tests2.py",
                        "script_args": ["-flag", "val"],
                        "upload_to_cipd": True,
                    },
                ],
                remote=sso_remote,
                checkout_with_repo=True,
                attempt_roll=True,
                roll_options=api.auto_roller.Options(remote=sso_remote),
            )
        )
        + api.buildbucket.ci_build(git_repo=remote)
        + api.auto_roller.success()
    )

    yield (
        api.test("use_json_cipd_manifest")
        + api.properties(
            InputProperties(
                script_configs=[
                    {
                        "script": "build-pkg.sh",
                        "upload_to_cipd": True,
                    }
                ],
                remote=remote,
                use_json_cipd_yaml_manifest=True,
            )
        )
        + api.buildbucket.ci_build(git_repo=remote)
    )

    yield (
        api.test("attempt_roll")
        + api.properties(
            InputProperties(
                script_configs=[
                    {
                        "script": "update.sh",
                    }
                ],
                remote=remote,
                attempt_roll=True,
                roll_dir="foo/bar",
                roll_options=api.auto_roller.Options(remote=remote),
            )
        )
        + api.auto_roller.success()
        + api.step_data("read commit message file", api.file.read_text("New commit."))
    )

    yield (
        api.test("custom_script_timeout")
        + api.properties(
            InputProperties(
                script_configs=[
                    {
                        "script": "update.sh",
                        "timeout_secs": 1200,
                    }
                ],
                remote=remote,
                attempt_roll=True,
                roll_options=api.auto_roller.Options(remote=remote),
            )
        )
        + api.auto_roller.success()
        + api.step_data("read commit message file", api.file.read_text("New commit."))
        + api.post_check(
            lambda check, steps: check(steps["run update.sh"].timeout == 1200.0)
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("ci_with_fuchsia_build")
        + api.properties(
            InputProperties(
                script_configs=[
                    {
                        "script": "run-tests.sh",
                    }
                ],
                remote=remote,
                jiri_manifest="manifest.xml",
                jiri_project="manifest",
                fint_params_path="fint_params",
            )
        )
        + api.buildbucket.ci_build(git_repo=remote)
    )

    yield (
        api.test("shallow_checkout")
        + api.properties(
            InputProperties(
                script_configs=[{"script": "run-tests.sh"}],
                remote=remote,
                shallow_checkout=True,
            )
        )
        + api.buildbucket.ci_build(git_repo=remote)
        + api.post_check(post_process.DoesNotRun, "checkout.cache")
        + api.post_check(
            post_process.StepCommandContains,
            "checkout.git fetch",
            ["--depth", "1"],
        )
        + api.post_process(post_process.DropExpectation)
    )
