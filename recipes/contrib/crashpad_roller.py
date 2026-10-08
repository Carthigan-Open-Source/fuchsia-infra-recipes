# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for automatically updating Crasphad and its sub-dependency - mini_chromium."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.contrib.crashpad_roller import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    checkout as checkout_module,
    git as git_module,
    git_checkout as git_checkout_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    file as file_module,
    json as json_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    context: context_module.API
    file: file_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    jiri: jiri_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    git: git_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties

CRASHPAD_PROJECT_NAME = "third_party/crashpad"
MINI_CHROMIUM_PROJECT_NAME = "chromium/mini_chromium"
CRASHPAD_REMOTE = "https://fuchsia.googlesource.com/third_party/crashpad"

COMMIT_MESSAGE = """\
[roll] Update crashpad and mini chromium
"""

PROJECT_LOG_FORMAT = """\
{project} {old}..{new} ({count} commits)
{commits}
"""

TEST_DEPS_DATA_TEMPLATE = """\
  '%s':
      Var('chromium_git') + '/linux-syscall-support.git@' +
      '8048ece6c16c91acfe0d36d1d3cc0890ab6e945c',
"""


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    checkout = api.checkout.with_options(
        remote=props.remote,
        manifest=props.manifest,
        project=props.project,
        fetch_packages=False,
        # Ignore the build input; we should always check out the manifest
        # repository at HEAD before updating the manifest to reduce the
        # likelihood of merge conflicts.
        build_input=build_pb2.Build.Input(),
    )

    revision = props.revision
    if not revision:
        revision = api.git.get_remote_branch_head(CRASHPAD_REMOTE, "refs/heads/master")

    with api.context(cwd=checkout.root_dir):
        update_crashpad_deps(api, revision, checkout.root_dir / props.import_in)

    commit_message = COMMIT_MESSAGE.format(
        builder=api.buildbucket.builder_name,
    )
    change = api.auto_roller.attempt_roll(
        api.auto_roller.Options(
            remote=props.remote,
        ),
        repo_dir=checkout.root_dir,
        commit_message=commit_message,
    )
    return api.auto_roller.raw_result(change)


def extract_revision_from_deps(
    api: DEPS, deps_path: config_types.Path, dep_name: str
) -> str:
    """Extracts the dependency version from Crashpad's DEPS file.

    Args:
      api (RecipeApi): Recipe API object.
      deps_path (Path): A path to a DEPS file.
      dep_name (str): The name of a dependency to extract from the DEPS file.

    Returns:
      A String containing the revision.
    """
    dep_id = f"crashpad/third_party/{dep_name}/{dep_name}"
    contents = api.file.read_text(
        name=f"read DEPS file for {dep_name}",
        source=deps_path,
        test_data=TEST_DEPS_DATA_TEMPLATE % dep_id,
    )
    m = re.search(r"\'%s\':[\s\S]*?\'(?P<revision>[0-9a-f]{40})\'," % dep_id, contents)
    if m:
        return m.group("revision")
    raise api.step.InfraFailure(f"failed to find {dep_id} in DEPS")


def update_crashpad_deps(
    api: DEPS, crashpad_revision: str, manifest: config_types.Path
) -> None:
    """Update manifest for all Crashpad dependencies.

    Args:
      api (RecipeApi): Recipe API object.
      crashpad_revision (str): SHA-1 hash representing the Crashpad revision
        to roll dependencies to.
      manifest (str): Path to the manifest to edit relative to project.

    Returns:
      A dictionary mapping of updated dependencies to their corresponding
      update logs.
    """
    with api.step.nest("crashpad"):
        update_manifest_project(
            api,
            manifest=manifest,
            project_name=CRASHPAD_PROJECT_NAME,
            revision=crashpad_revision,
        )

    # Checkout the Crashpad revision that we are rolling to in order to view
    # its sub-dependencies which are defined in the Crashpad repo's DEPS file
    crashpad_dir, _ = api.git_checkout(CRASHPAD_REMOTE, revision=crashpad_revision)
    crashpad_deps_path = crashpad_dir / "DEPS"
    mini_chromium_revision = extract_revision_from_deps(
        api, crashpad_deps_path, "mini_chromium"
    )

    with api.step.nest("mini_chromium"):
        update_manifest_project(
            api,
            manifest=manifest,
            project_name=MINI_CHROMIUM_PROJECT_NAME,
            revision=mini_chromium_revision,
        )


def update_manifest_project(
    api: DEPS, manifest: config_types.Path, project_name: str, revision: str
) -> None:
    """Updates the revision for a project in a manifest.

    Args:
        manifest (Path): Path to the Jiri manifest to update.
        project_name (str): Name of the project in the Jiri manifest to update.
        revision (str): SHA-1 hash representing the updated revision for
            project_name in the manifest.
    """
    changes = api.jiri.edit_manifest(
        manifest=manifest,
        projects={project_name: revision},
        test_data={"projects": [{"old_revision": "abc123", "new_revision": "def456"}]},
        name=f"jiri edit {project_name}",
    )
    if not changes["projects"]:
        api.step.active_result.presentation.step_text = (
            "manifest up-to-date, nothing to roll"
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "revision": "abc123",
            "project": "integration",
            "manifest": "fuchsia/minimal",
            "remote": "sso://fuchsia/integration",
            "import_in": "fuchsia/third_party/flower",
        }
        props.update(kwargs)
        return api.properties(**props)

    project_names = {
        "crashpad": CRASHPAD_PROJECT_NAME,
        "mini_chromium": MINI_CHROMIUM_PROJECT_NAME,
    }

    def noop_edit(name: str) -> recipe_test_api.TestData:
        return api.step_data(
            f"{name}.jiri edit {project_names[name]}",
            api.json.output({"projects": []}),
        )

    yield (
        api.test("DEPS_parsing_error", status="INFRA_FAILURE")
        + properties()
        + api.step_data(
            "read DEPS file for mini_chromium",
            api.raw_io.output_text("invalid content"),
        )
    )

    yield (
        api.test("missing_revision")
        + properties(revision="")
        + api.git.get_remote_branch_head(
            "git ls-remote", "fc4dc762688d2263b254208f444f5c0a4b91bc07"
        )
        + noop_edit("mini_chromium")
        + api.auto_roller.success()
    )

    yield (
        api.test("crashpad")
        + properties()
        + noop_edit("mini_chromium")
        + api.auto_roller.success()
    )

    yield (
        api.test("crashpad_and_mini_chromium")
        + properties()
        + api.auto_roller.success()
    )
