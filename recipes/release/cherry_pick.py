# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Cherry-pick one or more changes onto an integration.git release branch.

Inputs
  - Project: The project to apply cherry-pick(s) to.
  - Change(s):
    - Revision: The revision to cherry-pick.
    - Change-Id: The Gerrit change ID to cherry-pick.

Options
  - Prepare-branch: Short-circuit after ensuring project's branch exists.
  - Dryrun: Run recipe without modifying anything remotely.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.release.cherry_pick import InputProperties

from RECIPE_MODULES.fuchsia import (
    checkout as checkout_module,
    gerrit as gerrit_module,
    git as git_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
    release as release_module,
    sso as sso_module,
    utils as utils_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.fuchsia.utils import pluralize
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    context: context_module.API
    gerrit: gerrit_module.API
    git: git_module.API
    jiri: jiri_module.API
    json: json_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    release: release_module.API
    sso: sso_module.API
    step: step_module.API
    utils: utils_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    jiri: jiri_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    release: release_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    with api.step.nest("check inputs"):
        if not props.changes:
            return RawResult(
                summary_markdown="`changes` must be specified",
                status=common_pb2.FAILURE,
            )
        if not props.target_project:
            return RawResult(
                summary_markdown="`target_project` must be specified",
                status=common_pb2.FAILURE,
            )
        if not props.target_remote:
            return RawResult(
                summary_markdown="`target_remote` must be specified",
                status=common_pb2.FAILURE,
            )
        if not api.release.validate_branch(props.target_branch):
            return RawResult(
                summary_markdown='`target_branch` must start with "releases/"',
                status=common_pb2.FAILURE,
            )

        subimports = props.subimports
        if not subimports:
            subimports = [
                InputProperties.SubimportRepo(name="fuchsia", import_in="fuchsia/stem")
            ]

        repo = None
        for candidate_repo in props.integration_repo_options:
            regex = re.compile(f"^{candidate_repo.target_branch_regex}$")
            if regex.match(props.target_branch) or (
                # There may be cases where the branch name doesn't correctly
                # identify the repo, e.g. when cherry-picking to a branch like
                # teamfood or canary that exists in multiple integration
                # repositories. In this case we use the remote if it matches the
                # repository that the cherry-pick change is in. This isn't
                # perfect since it doesn't handle non-integration repos like
                # smart.git.
                api.sso.sso_to_https(props.target_remote)
                == api.sso.sso_to_https(candidate_repo.remote)
            ):
                repo = candidate_repo
                break

        assert repo, (
            f"None of the `integration_repo_options` branch regexes matches {props.target_branch!r}"
        )

        https_remote = api.sso.sso_to_https(repo.remote)

        # Assert target branch exists remotely.
        branch_revision = api.git.get_remote_branch_head(
            step_name="get target branch HEAD",
            url=https_remote,
            branch=props.target_branch,
        )
        if not branch_revision:
            return RawResult(
                summary_markdown=(
                    f"target branch {props.target_branch} does not exist"
                ),
                status=common_pb2.FAILURE,
            )

    api.step.empty(f"using integration repo {https_remote}")

    # Checkout at branch revision.
    checkout = api.checkout.fuchsia_with_options(
        build_input=build_pb2.Build.Input(
            gitiles_commit=common_pb2.GitilesCommit(
                id=branch_revision,
                project=repo.project,
                host=urlparse(https_remote).hostname,
            ),
        ),
        project=repo.project,
        manifest=repo.manifest,
        remote=repo.remote,
        # Skip for faster checkout.
        fetch_packages=False,
    )
    integration_root = checkout.project_path(repo.project)

    with api.step.nest("resolve release version"):
        # Attempt to increment candidate version.
        release_version = api.release.get_next_candidate_version(
            ref=branch_revision,
            repo_path=integration_root,
            candidate_version_increment=repo.candidate_version_increment,
        )
        # If this happens, it means something went wrong with the previous
        # cherry-pick.
        assert release_version, (
            f"{props.target_branch} branch HEAD is missing a version tag"
        )
        if api.git.get_remote_tag(url=https_remote, tag=release_version.tag_name):
            return RawResult(
                summary_markdown=(
                    f"release version conflict: attempting increment would "
                    f"conflict with existing tag {release_version.tag_name}, "
                    f"indicating branch {props.target_branch} has already "
                    f"moved forward"
                ),
                status=common_pb2.FAILURE,
            )

    change_details_map = {}
    with api.step.nest("get project info"), api.context(cwd=integration_root):
        project_list = api.jiri.project(
            projects=[props.target_project],
            list_remote=True,
        ).json.output
        # Under most circumstances, the project name is unique, so we just use
        # the first and only element in these cases. However, it is possible for
        # the project name to be duplicated, so we use the `target_remote`
        # property to disambiguate.
        project_info = None
        for info in project_list:
            if api.sso.sso_to_https(info["remote"]) == props.target_remote:
                project_info = info
                break
        if not project_info:
            # The target_project may have been given based on the repo name
            # which may differ from the actual jiri project name. Search for any
            # projects where the remote matches the target_remote and use if
            # there's only one.
            with api.context(cwd=checkout.root_dir):
                all_projects = api.jiri.project(list_remote=True).json.output
            matching_projects = []
            for info in all_projects:
                if api.sso.sso_to_https(info["remote"]) == props.target_remote:
                    matching_projects.append(info)
            if len(matching_projects) == 1:
                project_info = matching_projects[0]
            if not project_info:
                return RawResult(
                    summary_markdown=(
                        f"invalid project input: project {props.target_project} "
                        f"with remote {props.target_remote} is not in the checkout"
                    ),
                    status=common_pb2.FAILURE,
                )

        element_type = "project"

        # This hack is necessary because fuchsia.git is pinned as an <import>
        # rather than a <project> in integration.git.
        # TODO(fxbug.dev/385378627): Remove this hack by automatically detecting
        # when a repository is pinned as an <import>.
        def update_project_info(
            project_info: dict[str, Any], element_type: str
        ) -> tuple[dict[str, Any], str]:
            for subimport in subimports:
                if project_info[
                    "name"
                ] == subimport.name and "/integration/" not in project_info.get(
                    "manifest", ""
                ):
                    project_info["manifest"] = str(
                        integration_root / subimport.import_in
                    )
                    element_type = "import"
                    break
            return project_info, element_type

        project_info, element_type = update_project_info(project_info, element_type)
        manifest_element = api.jiri.read_manifest_element(
            project_info["manifest"], element_type, project_info["name"]
        )
        # Fall back to computing the Gerrit host from the remote if `gerrithost`
        # is not set, as will be the case if the element type is "import".
        if gerrit_host := manifest_element.get("gerrithost"):
            gerrit_host = api.gerrit.normalize_host(gerrit_host)
        else:
            gerrit_host = api.gerrit.host_from_remote_url(manifest_element["remote"])
        # Run integrity checks: ensure `revision` is equivalent to the current
        # revision for `change_id`.
        for change_info in props.changes:
            change_details = api.gerrit.change_details(
                name="get change details",
                change_id=change_info.change_id,
                host=gerrit_host,
                query_params=["CURRENT_REVISION", "MESSAGES"],
                test_data=api.json.test_api.output(
                    {
                        "id": "myProject~3965",
                        "current_revision": "foo",
                        "current_revision_number": 1,
                        "revisions": {
                            "foo": {
                                "_number": 1,
                            },
                        },
                        "messages": [],
                    }
                ),
            ).json.output
            change_details_map[change_info.change_id] = change_details
            change_revision = change_details["current_revision"]
            change_info.change_url = f"https://{gerrit_host}/c/{props.target_project}/+/{change_info.change_id}"
            if change_info.revision != change_revision:
                return RawResult(
                    summary_markdown=(
                        f"revision integrity check failed: specified revision "
                        f"{change_info.revision} is not equal to the resolved "
                        f"change revision {change_revision}, indicating that "
                        f"{change_info.change_url} may have been updated "
                        f"recently"
                    ),
                    status=common_pb2.FAILURE,
                )

    # Repos that roll into subimport repos like fuchsia.git need to be first
    # rolled into the subimport repo and then that commit needs to be rolled
    # into integration. These can by distinguished by manifest paths that
    # are under manifests/ in the subimport repo root dir.
    project_rolls_into_subimport = False

    with (
        api.step.nest(f"apply {pluralize('cherry-pick', len(props.changes))}"),
        api.context(cwd=api.path.cast_to_path(project_info["path"])),
    ):
        for subimport in subimports:
            subimport_project_info = checkout.project(subimport.name)
            subimport_root = api.path.cast_to_path(subimport_project_info["path"])
            if (
                project_info["manifest"].startswith(str(subimport_root / "manifests"))
                and project_info["name"] != subimport.name
            ):
                project_rolls_into_subimport = True
                break
        commit_msgs = []
        for change_info in props.changes:
            with api.step.nest(str(change_info.change_id)):
                base_revision = api.git.get_hash()
                # Ensure revision is fetched.
                api.git.fetch("origin", refspec=change_info.revision)
                try:
                    api.git.cherry_pick(change_info.revision)
                # On failure, raise a helpful exception.
                except api.step.StepFailure:
                    summary = f"cannot cleanly cherry-pick {change_info.change_url} revision {change_info.revision} onto base revision {base_revision} on branch {props.target_branch}"
                    comment_on_failure(
                        api,
                        gerrit_host,
                        change_info,
                        change_details_map[change_info.change_id],
                        f"Failed to cherry-pick onto {props.target_branch}. This usually indicates a merge conflict.",
                    )
                    return RawResult(
                        summary_markdown=summary,
                        status=common_pb2.FAILURE,
                    )
                commit_msgs.append(
                    api.git.get_commit_message(commit=change_info.revision)
                )
        try:
            api.git.push(
                refs=[f"HEAD:refs/heads/{props.target_branch}"],
                dryrun=props.dryrun,
            )
        except api.step.StepFailure as e:
            for change_info in props.changes:
                if change_info.change_id in change_details_map:
                    comment_on_failure(
                        api,
                        gerrit_host,
                        change_info,
                        change_details_map[change_info.change_id],
                        f"Failed to submit cherry-pick: {e.reason or str(e)}",
                    )
            raise
        new_revision = api.git.get_hash()

    def update_pin() -> None:
        api.jiri.init()
        if element_type == "project":
            edit_manifest_kwarg = "projects"
        elif element_type == "import":
            edit_manifest_kwarg = "imports"
        else:  # pragma: nocover
            raise ValueError(f"invalid element_type {element_type!r}")
        kwargs = {edit_manifest_kwarg: {project_info["name"]: new_revision}}
        api.jiri.edit_manifest(
            manifest=project_info["manifest"],
            **kwargs,
        )
        short_rev = api.release.shorten_revision(new_revision)
        urls = ", ".join(c.change_url for c in props.changes)
        commit_message = (
            f"Update {props.target_project} to {short_rev} after cherry-pick {urls}"
            + "\n\n"
            + "\n\n".join(commit_msgs)
        )
        api.git.commit(
            message=api.release.format_commit_message(commit_message),
            all_tracked=True,
        )

    if project_rolls_into_subimport:
        with (
            api.context(cwd=subimport_root),
            api.step.nest(f"update {subimport.name}") as presentation,
        ):
            update_pin()
            with api.context(infra_steps=True):
                api.git.push(
                    step_name=f"push roll into {subimport.name}.git",
                    refs=[f"HEAD:refs/heads/{props.target_branch}"],
                    atomic=True,
                    dryrun=props.dryrun,
                )
                # Update the new_revision and project info to refer to the
                # subimport roll commit as the new commit to roll into
                # integration.
                new_revision = api.git.get_hash()
                project_info = subimport_project_info
                props.target_project = subimport.name
                project_info, element_type = update_project_info(
                    project_info, element_type
                )

    # On successful cherry-pick, update project pin in integration.
    with (
        api.context(cwd=integration_root),
        api.step.nest("update integration") as presentation,
    ):
        if props.target_project != repo.project:
            update_pin()
        with api.context(infra_steps=True):
            release_revision = api.git.get_hash()
            api.git.tag(release_version.tag_name, step_name="tag release")
            # Push commit and release version.
            api.git.push(
                step_name="push release",
                refs=[
                    f"HEAD:refs/heads/{props.target_branch}",
                    f"refs/tags/{release_version.tag_name}",
                ],
                atomic=True,
                dryrun=props.dryrun,
            )
        api.release.set_output_properties(
            presentation,
            release_revision,
            release_version,
            https_remote,
        )

    if not props.dryrun and props.downstream_builders:
        api.release.lookup_builds(
            builders=props.downstream_builders,
            revision=release_revision,
            remote=https_remote,
        )


def comment_on_failure(
    api: DEPS,
    gerrit_host: str,
    change_info: InputProperties.ChangeInfo,
    change_details: dict[str, Any],
    message: str,
) -> None:
    tag = "autogenerated:cherry-pick-failed"

    build_url = f"https://ci.chromium.org/b/{api.buildbucket.build.id}"
    full_message = f"{message}\n\nSee build: {build_url}"
    try:
        api.gerrit.ensure_patchset_comment(
            f"comment on CL {change_info.change_id} failure",
            change_details,
            gerrit_host,
            full_message,
            tag,
            dry_run=False,
        )
    except api.step.StepFailure as e:
        step_result = api.step.empty(f"failed to comment on CL {change_info.change_id}")
        step_result.presentation.status = api.step.WARNING
        step_result.presentation.step_text = str(e)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    default_target_project = "test-project"

    branch_version = api.release.ref_to_release_version(
        "releases/0.20200101.0.1",
        nesting="resolve release version",
    )
    version_does_not_exist = api.step_data(
        "resolve release version.get remote tag", api.raw_io.stream_output_text("")
    )

    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        defaults = {
            "changes": [InputProperties.ChangeInfo(revision="foo", change_id="Ia123b")],
            "target_project": default_target_project,
            "target_remote": "https://fuchsia.googlesource.com/test-project",
            "target_branch": "releases/targetbranch",
            "integration_repo_options": [
                InputProperties.IntegrationRepo(
                    target_branch_regex=r".*",
                    project="bar-integration",
                    manifest="bar-manifest",
                    remote="sso://fuchsia/bar-integration",
                ),
            ],
        }
        props = {**defaults, **kwargs}
        if props.get("changes") is not None:
            props["changes"] = [
                InputProperties.ChangeInfo(**c) if isinstance(c, dict) else c
                for c in props["changes"]
            ]
        if props.get("integration_repo_options") is not None:
            props["integration_repo_options"] = [
                InputProperties.IntegrationRepo(**r) if isinstance(r, dict) else r
                for r in props["integration_repo_options"]
            ]
        proto_kwargs = {k: v for k, v in props.items() if v is not None}
        return api.properties(InputProperties(**proto_kwargs))

    project_info = api.jiri.read_manifest_element(
        default_target_project,
        test_output={
            "manifest": "fuchsia/manifest",
            "path": default_target_project,
            "gerrithost": "https://fuchsia-review.googlesource.com",
        },
        nesting="get project info",
    )
    merge_conflict = api.step_data(
        "apply 1 cherry-pick.Ia123b.git cherry-pick", retcode=1
    )

    yield (api.test("missing_changes", status="FAILURE") + properties(changes=None))
    yield (
        api.test("missing_target_project", status="FAILURE")
        + properties(target_project=None)
    )
    yield (
        api.test("missing_target_remote", status="FAILURE")
        + properties(target_remote=None)
    )
    yield (
        api.test("invalid_branch_input", status="FAILURE")
        + properties(
            target_branch="invalidbranch",
        )
    )

    yield (
        api.test("branch_does_not_exist", status="FAILURE")
        + properties()
        + api.step_data(
            "check inputs.get target branch HEAD",
            api.raw_io.stream_output_text(""),
        )
    )

    yield (
        api.test("release_version_conflict", status="FAILURE")
        + properties()
        + branch_version
    )

    yield (
        api.test("invalid_project_input", status="FAILURE")
        + properties()
        + branch_version
        + version_does_not_exist
        + api.step_data("get project info.jiri project", api.jiri.project([]))
    )

    yield (
        api.test("failed_integrity_check", status="FAILURE")
        + properties(
            changes=[{"revision": "notcurrent", "change_id": "Ia123b"}],
        )
        + branch_version
        + version_does_not_exist
        + project_info
    )

    yield (
        api.test("cherry_pick")
        + properties(downstream_builders=["a/b/c"])
        + branch_version
        + version_does_not_exist
        + project_info
    )

    yield (
        api.test("integration_mapping")
        + properties(
            target_remote="https://fuchsia.googlesource.com/test-project",
            target_branch="releases/f123",
            integration_repo_options=[
                {
                    "target_branch_regex": "releases/DOES-NOT-MATCH",
                    "project": "foo-integration",
                    "manifest": "foo-manifest",
                    "remote": "sso://fuchsia/foo-integration",
                },
                # This is the integration repo that should be chosen because
                # it's the first one for which the `target_remote` and
                # `target_branch_regex` match the `target_remote` and
                # `target_branch` properties.
                {
                    "target_branch_regex": r"releases/f\d+",
                    "project": "bar-integration",
                    "manifest": "bar-manifest",
                    "remote": "sso://fuchsia/bar-integration",
                },
            ],
        )
        + branch_version
        + version_does_not_exist
        + project_info
        + api.post_process(
            post_process.MustRun,
            "using integration repo https://fuchsia.googlesource.com/bar-integration",
        )
    )

    yield (
        api.test("cherry_pick_into_fuchsia")
        + properties()
        + branch_version
        + version_does_not_exist
        + api.step_data("get project info.jiri project", api.jiri.project([]))
        + api.step_data(
            "get project info.jiri project (2)",
            api.jiri.project(
                [
                    {
                        "name": "project/test-project",
                        "path": "[START_DIR]/test-project",
                        "remote": "https://fuchsia.googlesource.com/test-project",
                        "revision": "c22471f4e3f842ae18dd9adec82ed9eb78ed1127",
                        "manifest": "[START_DIR]/fuchsia/manifests/test-project",
                    }
                ]
            ),
        )
        + api.jiri.read_manifest_element(
            "project/test-project",
            test_output={
                "manifest": "[START_DIR]/fuchsia/manifests/test-project",
                "path": "[START_DIR]/test-project",
                "gerrithost": "https://fuchsia-review.googlesource.com",
            },
            nesting="get project info",
        )
        + api.step_data(
            "apply 1 cherry-pick.jiri project",
            api.jiri.project(
                [
                    {
                        "name": "fuchsia",
                        "path": "[START_DIR]/fuchsia",
                        "remote": "https://fuchsia.googlesource.com/fuchsia",
                        "revision": "c22471f4e3f842ae18dd9adec82ed9eb78ed1127",
                        "manifest": "fuchsia/manifest",
                    }
                ]
            ),
        )
    )

    yield (
        api.test("cherry_pick_recipes")
        + properties(
            target_project="infra/recipes",
            target_remote="https://fuchsia.googlesource.com/infra/recipes",
        )
        + branch_version
        + version_does_not_exist
        + api.jiri.read_manifest_element(
            "infra/recipes",
            test_output={
                "manifest": "fuchsia/manifest",
                "path": "infra/recipes",
                "gerrithost": "https://fuchsia-review.googlesource.com",
            },
            nesting="get project info",
        )
    )

    yield (
        api.test("merge_conflict", status="FAILURE")
        + properties()
        + branch_version
        + version_does_not_exist
        + project_info
        + merge_conflict
        + api.post_process(
            post_process.MustRun,
            "apply 1 cherry-pick.Ia123b.comment on CL Ia123b failure",
        )
    )

    yield (
        api.test("merge_conflict_already_commented", status="FAILURE")
        + properties()
        + branch_version
        + version_does_not_exist
        + project_info
        + merge_conflict
        + api.step_data(
            "get project info.get change details",
            api.json.output(
                {
                    "id": "myProject~3965",
                    "current_revision": "foo",
                    "current_revision_number": 1,
                    "revisions": {
                        "foo": {
                            "_number": 1,
                        },
                    },
                    "messages": [
                        {
                            "_revision_number": 1,
                            "tag": "autogenerated:cherry-pick-failed",
                            "message": "some failure message",
                        }
                    ],
                }
            ),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "apply 1 cherry-pick.Ia123b.comment on CL Ia123b failure",
        )
    )

    yield (
        api.test("comment_failure", status="FAILURE")
        + properties()
        + branch_version
        + version_does_not_exist
        + project_info
        + merge_conflict
        + api.step_data(
            "apply 1 cherry-pick.Ia123b.comment on CL Ia123b failure",
            retcode=1,
        )
    )

    yield (
        api.test("push_failure", status="FAILURE")
        + properties()
        + branch_version
        + version_does_not_exist
        + project_info
        + api.step_data("apply 1 cherry-pick.git push", retcode=1)
        + api.post_process(
            post_process.MustRun,
            "apply 1 cherry-pick.comment on CL Ia123b failure",
        )
    )

    # TODO(fxbug.dev/385378627): Remove this when removing the special case for
    # treating fuchsia as an <import>.
    yield (
        api.test("fuchsia_dot_git")
        + properties(
            target_project="fuchsia",
            target_remote="https://fuchsia.googlesource.com/fuchsia",
        )
        + branch_version
        + version_does_not_exist
        + api.jiri.read_manifest_element(
            "fuchsia",
            test_output={
                "manifest": "fuchsia/manifest",
                "path": ".",
                "remote": "https://fuchsia.googlesource.com/fuchsia",
            },
            nesting="get project info",
        )
    )
