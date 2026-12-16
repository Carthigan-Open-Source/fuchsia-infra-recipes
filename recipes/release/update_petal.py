# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Upload a CL to update project or package(s) on a release branch.

Inputs
  - Project: The project to update.
  - Revision: The revision to update to.

  or

  - Packages: The package(s) to update.
  - Version: The version to update to.

Options
  - Dryrun: Run recipe without modifying anything remotely.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.release.update_petal import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    checkout as checkout_module,
    git as git_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
    release as release_module,
    sso as sso_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    checkout: checkout_module.API
    context: context_module.API
    git: git_module.API
    jiri: jiri_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    release: release_module.API
    sso: sso_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    jiri: jiri_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    with api.step.nest("check inputs"):
        if not props.target_project and not props.packages:
            api.step.empty(
                "missing project or package input",
                step_text="at least one of `project` or `packages` must be specified",
                status=api.step.FAILURE,
            )
        if (props.revision and not props.target_project) or (
            props.target_project and not props.revision
        ):
            api.step.empty(
                "invalid project input",
                step_text="`revision` and `project` must be specified together",
                status=api.step.FAILURE,
            )
        if (props.version and not props.packages) or (
            props.packages and not props.version
        ):
            api.step.empty(
                "invalid package input",
                step_text="`version` and `packages` must be specified together",
                status=api.step.FAILURE,
            )
        if props.packages and not props.lockfiles:
            api.step.empty(
                "missing lockfiles input",
                step_text="`lockfiles` must be specified if `packages` are",
                status=api.step.FAILURE,
            )
        if not props.bug:
            api.step.empty(
                "missing bug input",
                step_text="`bug` must be specified",
                status=api.step.FAILURE,
            )
        if not api.release.validate_branch(props.target_branch):
            api.step.empty(
                "invalid target branch input",
                step_text='`target_branch` must start with "releases/"',
                status=api.step.FAILURE,
            )
        # Assert target branch exists remotely.
        https_remote = api.sso.sso_to_https(props.remote)
        branch_revision = api.git.get_remote_branch_head(
            step_name="get target branch HEAD",
            url=https_remote,
            branch=props.target_branch,
        )
        if not branch_revision:
            api.step.empty(
                "target branch does not exist",
                step_text=f"target branch {props.target_branch} does not exist",
                status=api.step.FAILURE,
            )

    # Checkout at branch revision.
    checkout = api.checkout.fuchsia_with_options(
        build_input=build_pb2.Build.Input(
            gitiles_commit=common_pb2.GitilesCommit(
                id=branch_revision,
                project=props.project,
                host=urlparse(https_remote).hostname,
            ),
        ),
        project=props.project,
        manifest=props.manifest,
        remote=props.remote,
        # Skip for faster checkout.
        fetch_packages=False,
    )
    if not props.roll_project:
        props.roll_project = props.project
    roll_repo_info = checkout.project(props.roll_project)
    roll_repo_root = api.path.cast_to_path(roll_repo_info["path"])
    # If updating a project, move its pin in integration to `revision`.
    if props.target_project:
        with api.step.nest("update project"), api.context(cwd=roll_repo_root):
            # The target manifest can be directed by a property. If the target
            # manifest is not specified, use a Jiri project query to identify
            # the target manifest.
            target_manifest = props.target_manifest
            if not target_manifest:
                project_info = api.jiri.project(
                    projects=[props.target_project],
                    list_remote=True,
                ).json.output
                if not project_info:
                    api.step.empty(
                        "invalid project input",
                        step_text=(
                            f"project {props.target_project} does not exist in the checkout"
                        ),
                        status=api.step.FAILURE,
                    )
                target_manifest = project_info[0]["manifest"]
            api.jiri.edit_manifest(
                manifest=target_manifest,
                projects={props.target_project: props.revision},
            )
            commit_message = f"Update {props.target_project} to {props.revision}"

    # If updating package(s), move their pins in integration to `version` and
    # update lockfiles.
    else:
        with api.step.nest("update packages"), api.context(cwd=roll_repo_root):
            package_names = sorted(set(props.packages))
            packages = api.jiri.package(packages=package_names)
            for package in packages:
                api.jiri.edit_manifest(
                    manifest=package["manifest"],
                    packages={package["name"]: props.version},
                )
            for lock_entry in props.lockfiles:
                manifest, lock = lock_entry.split("=")
                api.jiri.resolve(
                    local_manifest=True,
                    output=lock,
                    manifests=[manifest],
                )
            if len(package_names) == 1:
                descriptor = package_names[0]
            elif common_prefix := common_package_prefix(package_names):
                descriptor = f"{common_prefix} packages"
            else:
                descriptor = f"{len(packages)} packages"
            commit_message = f"Update {descriptor} to {props.version}\n\n" + "\n".join(
                f"- {p}" for p in package_names
            )

    if props.dryrun:  # pragma: no cover
        return

    commit_message = api.release.format_commit_message(
        commit_message,
        footers=[f"Bug: {props.bug}"],
        # Unnecessary because it's added by the auto_roller module.
        include_build_url=False,
    )
    change = api.auto_roller.attempt_roll(
        api.auto_roller.Options(
            remote=roll_repo_info["remote"],
            upstream_ref=props.target_branch,
            reviewer_emails=[props.reviewer],
            # Never attempt to submit the CL since it will require additional
            # approvals.
            dry_run=True,
        ),
        repo_dir=roll_repo_root,
        commit_message=commit_message,
    )
    return api.auto_roller.raw_result(change)


def common_package_prefix(packages: Sequence[str]) -> str:
    """Given a list of package names, find the longest common prefix.

    Returns an empty string if there is no common prefix.

    E.g.:
        [
            "fuchsia/foo/bar/linux-amd64",
            "fuchsia/foo/linux-amd64",
            "fuchsia/foo/mac-amd64",
        ] -> "fuchsia/foo"
    """
    split_packages = [p.split("/") for p in packages]
    longest_package = max(split_packages, key=len)
    for i in range(len(longest_package)):
        for split_package in split_packages:
            if i >= len(split_package) or split_package[i] != longest_package[i]:
                return "/".join(split_package[:i])
    return packages[0]  # pragma: no cover


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    default_packages = ["fuchsia/foo/linux-amd64", "fuchsia/foo/linux-arm64"]

    def properties(
        packages: Sequence[str] | None = None,
        target_project: str = "",
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        props = {
            "packages": packages,
            "version": "version:abc" if packages else "",
            "target_project": target_project,
            "revision": "foo" if target_project else "",
            "lockfiles": ["foo/bar=baz.lock"],
            "bug": "123456",
            "target_branch": "releases/targetbranch",
            "project": "integration",
            "manifest": "integration",
            "remote": "sso://fuchsia/integration",
            "reviewer": "foo@google.com",
        }
        props.update(kwargs)
        return api.properties(InputProperties(**props))

    def package_info(package_names: Iterable[str]) -> recipe_test_api.TestData:
        return api.step_data(
            "update packages.jiri package",
            api.jiri.package(
                [
                    {"name": pkg, "path": pkg, "manifest": "test/manifest"}
                    for pkg in package_names
                ]
            ),
        )

    yield api.test("missing_project_or_package_input", status="FAILURE")
    yield (
        api.test("missing_revision_input", status="FAILURE")
        + properties(target_project="test-project", revision="")
    )
    yield (
        api.test("missing_project_input", status="FAILURE")
        + properties(target_project="", revision="foo")
    )
    yield (
        api.test("missing_version_input", status="FAILURE")
        + properties(packages=default_packages, version="")
    )
    yield (
        api.test("missing_packages_input", status="FAILURE")
        + properties(version="version:abc")
    )
    yield (
        api.test("missing_lockfiles_input", status="FAILURE")
        + properties(packages=default_packages, lockfiles=[])
    )
    yield (
        api.test("missing_bug_input", status="FAILURE")
        + properties(
            packages=default_packages,
            bug="",
        )
    )
    yield (
        api.test("invalid_branch_input", status="FAILURE")
        + properties(
            packages=default_packages,
            target_branch="invalidbranch",
        )
    )
    yield (
        api.test("branch_does_not_exist", status="FAILURE")
        + properties(
            packages=default_packages,
        )
        + api.step_data(
            "check inputs.get target branch HEAD", api.raw_io.stream_output_text("")
        )
    )
    yield (
        api.test("invalid_project_input", status="FAILURE")
        + properties(
            target_project="test-project",
        )
        + api.step_data("update project.jiri project", api.jiri.project([]))
    )
    yield (
        api.test("update_project")
        + properties(
            target_project="test-project",
        )
        + api.step_data(
            "update project.jiri project",
            api.jiri.package(
                [
                    {
                        "name": "test-project",
                        "manifest": "fuchsia/manifest",
                        "path": "path/to/project",
                        "gerrithost": "https://fuchsia-review.googlesource.com",
                    },
                ]
            ),
        )
    )
    yield (
        api.test("update_packages")
        + properties(
            packages=default_packages,
        )
        + package_info(default_packages)
    )
    yield (
        api.test("update_one_package")
        + properties(
            packages=["fuchsia/foo/linux-amd64"],
        )
        + package_info(["fuchsia/foo/linux-amd64"])
    )
    yield (
        api.test("update_packages_no_common_prefix")
        + properties(
            packages=["fuchsia/foo/linux-amd64", "foo/bar/baz"],
        )
        + package_info(["fuchsia/foo/linux-amd64", "foo/bar/baz"])
    )
