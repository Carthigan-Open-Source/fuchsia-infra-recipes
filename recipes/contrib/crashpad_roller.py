# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for automatically updating Crasphad and its sub-dependency - mini_chromium."""

from collections import OrderedDict

import re

from PB.recipes.fuchsia.contrib.crashpad_roller import InputProperties

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/buildbucket_util",
    "fuchsia/git",
    "fuchsia/git_checkout",
    "fuchsia/jiri",
    "recipe_engine/buildbucket",
    "recipe_engine/context",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

PROPERTIES = InputProperties

CRASHPAD_PROJECT_NAME = "third_party/crashpad"
MINI_CHROMIUM_PROJECT_NAME = "chromium/mini_chromium"
CRASHPAD_REMOTE = "https://fuchsia.googlesource.com/third_party/crashpad"
CRASHPAD_SUBMODULE_PATH = "third_party/crashpad/src"
MINI_CHROMIUM_SUBMODULE_PATH = "third_party/mini_chromium/src"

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


def RunSteps(api, props):
    with api.context(infra_steps=True):
        api.jiri.init(use_lock_file=True)
        api.jiri.import_manifest(props.manifest, props.remote, props.project)
        api.jiri.update(run_hooks=False)

    # If editing jiri manifest, change will be in integration.git.
    if props.is_submodule:
        commit_dir = api.path.start_dir
    else:
        commit_dir = api.path.start_dir / props.project

    revision = props.revision
    if not revision:
        revision = api.git.get_remote_branch_head(CRASHPAD_REMOTE, "refs/heads/master")

    manifest_path = api.path.start_dir / props.project / props.import_in
    update_crashpad_deps(api, revision, manifest_path, CRASHPAD_SUBMODULE_PATH)

    # Update lockfiles
    if not props.is_submodule:
        with api.context(cwd=commit_dir):
            for lock_entry in props.lockfiles:
                fields = lock_entry.split("=")
                manifest = fields[0]
                lock = fields[1]
                api.jiri.resolve(local_manifest=True, output=lock, manifests=[manifest])

    # Land the changes
    commit_message = COMMIT_MESSAGE.format(
        builder=api.buildbucket.builder_name,
        build_id=api.buildbucket_util.id,
    )
    change = api.auto_roller.attempt_roll(
        api.auto_roller.Options(
            remote=props.remote,
        ),
        repo_dir=commit_dir,
        commit_message=commit_message,
    )
    return api.auto_roller.raw_result(change)


def extract_revision_from_deps(api, deps_path, dep_name):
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


def update_crashpad_deps(api, crashpad_revision, manifest, submodule_path):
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
            submodule_path=submodule_path,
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
            submodule_path=MINI_CHROMIUM_SUBMODULE_PATH,
            revision=mini_chromium_revision,
        )


def update_manifest_project(api, manifest, project_name, submodule_path, revision):
    """Updates the revision for a project in a manifest.

    Args:
        manifest (Path): Path to the Jiri manifest to update.
        project_name (str): Name of the project in the Jiri manifest to update.
        submodule_path (str): Path to submodule project.
        revision (str): SHA-1 hash representing the updated revision for
            project_name in the manifest.
    """
    try:
        changes = api.jiri.edit_manifest(
            manifest=manifest,
            projects=[(project_name, revision)],
            test_data={
                "projects": [{"old_revision": "abc123", "new_revision": "def456"}]
            },
            name=f"jiri edit {project_name}",
        )
        if not changes["projects"]:
            api.step.active_result.presentation.step_text = (
                "manifest up-to-date, nothing to roll"
            )

    except api.step.StepFailure:
        api.git.submodule_update(
            paths=submodule_path,
            # We don't initialize submodules during the checkout. `git
            # submodule update` doesn't work on uninitialized submodules, so we
            # have to initialize the submodules that we're rolling.
            init=True,
            # Don't bother fetching objects.
            fetch=False,
        )
        api.git.fetch("origin", revision)
        api.git.raw_checkout(ref="FETCH_HEAD")


def GenTests(api):
    def properties(**kwargs):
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

    def noop_edit(name):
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
        api.test("crashpad_roll_with_lockfile")
        + properties(lockfiles=["manifest/foo=jiri.lock"])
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

    yield (
        api.test("submodules")
        + properties(is_submodule=True)
        + api.step_data("crashpad.jiri edit third_party/crashpad", retcode=1)
        + api.step_data("mini_chromium.jiri edit chromium/mini_chromium", retcode=1)
        + api.auto_roller.success()
    )
