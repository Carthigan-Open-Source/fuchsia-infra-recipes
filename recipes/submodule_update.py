# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for update submodule pins."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.submodule_update import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    cipd_ensure as cipd_ensure_module,
    git as git_module,
    git_checkout as git_checkout_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    cipd_ensure: cipd_ensure_module.API
    context: context_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    jiri: jiri_module.API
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


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    checkout = api.checkout.fuchsia_with_options(
        project=props.project,
        manifest=props.manifest,
        remote=props.remote,
        # Skip for faster checkout.
        fetch_packages=False,
    )

    branch = api.buildbucket.build.input.gitiles_commit.ref

    with api.step.nest("checkout super project"):
        superproject_path, superproject_revision = api.git_checkout(
            props.superproject,
            submodules=False,
            revision=branch,
        )

    with api.context(cwd=checkout.root_dir):
        projects = api.jiri.project(
            test_data=[
                {
                    "name": "fuchsia",
                    "remote": props.superproject,
                    "relativePath": ".",
                }
            ]
        ).json.output

    superproject_info = None
    for project in projects:
        if project["remote"] == props.superproject:
            superproject_info = project
            break
    assert superproject_info, f"no project with remote={props.superproject}"

    # Check out the superproject in the Jiri checkout at the same revision as
    # the pure-git superproject checkout, to ensure we get the correct submodule
    # revision for any projects that are pinned in Jiri manifests in the
    # superproject itself.
    with api.context(cwd=checkout.root_dir / superproject_info["relativePath"]):
        api.git.fetch(repository="origin", refspec=branch)
        api.git.raw_checkout(ref=superproject_revision)

    jiri_projects_path = api.path.mkstemp("jiri-projects-json")
    with api.context(cwd=checkout.root_dir):
        api.jiri.project(
            out=jiri_projects_path,
            local_manifest_projects=[superproject_info["name"]],
            name="jiri project with local manifests",
        )

    json_input = {
        "superproject_path": superproject_path,
        "jiri_projects_path": jiri_projects_path,
    }
    submodule_update = api.cipd_ensure(
        api.resource("cipd.ensure"),
        "fuchsia/infra/submodule_update/${platform}",
    )
    cmd = [
        submodule_update,
        "integration_update",
        "-json-input",
        api.json.input(json_input),
        "-json-output",
        api.json.output(),
    ]

    step = None
    try:
        step = api.step("integration update", cmd)
    except api.step.StepFailure as e:
        step = e.result
        raise
    finally:
        if step:
            step.presentation.logs["json input"] = api.json.dumps(json_input, indent=2)

    commit_message_lines = [
        "[submodules] Update submodule pins",
        "",
        "This change synchronizes submodule revisions with Jiri manifest state.",
        "These revisions have no bearing on Fuchsia builds or local checkouts",
        "and are only used by Code Search.",
        "",
        "If you wish to update a repository's revision, update the corresponding",
        "Jiri manifest and the change will automatically be synchronized to",
        "submodules.",
        "",
    ]

    with api.context(cwd=superproject_path):
        props.roll_options.upstream_ref = props.roll_options.upstream_ref or branch
        change = api.auto_roller.attempt_roll(
            props.roll_options,
            repo_dir=superproject_path,
            commit_message="\n".join(commit_message_lines),
            author_override=None,
            raise_on_failure=False,
        )
        return api.auto_roller.raw_result(change)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(dry_run: bool = False) -> recipe_test_api.TestData:
        props = {
            "manifest": "flower",
            "remote": "https://fuchsia.googlesource.com/integration",
            "superproject": "https://fuchsia.googlesource.com/superproject",
            "roll_options": api.auto_roller.Options(
                dry_run=dry_run,
                force_submit=True,
                remote="https://fuchsia.googlesource.com/superproject",
            ),
        }
        return api.properties(InputProperties(**props))

    yield api.buildbucket_util.test("basic", repo="fuchsia") + properties()

    yield api.buildbucket_util.test("dry_run") + properties(dry_run=True)

    yield (
        api.buildbucket_util.test("failure", status="FAILURE")
        + properties()
        + api.step_data("integration update", retcode=1)
    )
