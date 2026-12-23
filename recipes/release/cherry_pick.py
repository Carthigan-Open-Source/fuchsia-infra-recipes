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
from typing import Any, cast
from urllib.parse import urlparse

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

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

# TODO(https://fxbug.dev/580949836): Remove temporary third_party/luci-go
# override once commit-message redaction has been verified in fuchsia.git.
TEST_REDACT_PROJECTS = frozenset({"third_party/luci-go"})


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
    with api.step.nest("get project info") as presentation:
        projects = api.jiri.project_pins(checkout.root_dir)
        candidate = projects.get(props.target_project)
        target_node = (
            candidate
            if candidate
            and api.sso.sso_to_https(candidate.remote) == props.target_remote
            else None
        )
        remote_matches = []
        if not target_node:
            # `target_project` may have been given based on the repo name, which
            # may differ from the Jiri project name; fall back to a unique
            # remote match.
            remote_matches = [
                p
                for p in projects.values()
                if api.sso.sso_to_https(p.remote) == props.target_remote
            ]
            if len(remote_matches) == 1:
                target_node = remote_matches[0]
        if not target_node:
            if not remote_matches:
                # The change was uploaded to a repository that the release
                # branch doesn't use, e.g. the public mirror of a repository
                # that the branch pins to an internal copy of. Retrying won't
                # help, so tell the author and let `auto_submit` know to stop
                # retrying. Only set the property once the comment is posted,
                # so a failure to comment still fails `auto_submit`.
                change_host = api.gerrit.host_from_remote_url(props.target_remote)
                for change_info in props.changes:
                    api.gerrit.ensure_patchset_comment(
                        f"comment on CL {change_info.change_id}",
                        get_change_details(api, change_host, change_info.change_id),
                        change_host,
                        # Only mention the change's own repository, since the
                        # comment may be public and the release branch's
                        # repositories may not be.
                        f"This change can't be cherry-picked onto "
                        f"{props.target_branch} because that release branch "
                        f"doesn't use {props.target_remote}. Upload the change "
                        f"to the repository that the release branch uses "
                        f"instead.\n\nSee build: "
                        f"https://ci.chromium.org/b/{api.buildbucket.build.id}",
                        api.release.CHERRY_PICK_WRONG_REPO_TAG,
                        dry_run=props.dryrun,
                    )
                presentation.properties[api.release.USER_ERROR_PROPERTY] = True
            return RawResult(
                summary_markdown=(
                    f"invalid project input: project {props.target_project} "
                    f"with remote {props.target_remote} is not in the checkout"
                ),
                status=common_pb2.FAILURE,
            )

        # Fall back to computing the Gerrit host from the remote if `gerrit_host`
        # is not set in the manifest (for example on `<import>` elements without
        # a corresponding `<project>` `gerrithost` attribute).
        if target_node.gerrit_host:
            gerrit_host = api.gerrit.normalize_host(target_node.gerrit_host)
        else:
            gerrit_host = api.gerrit.host_from_remote_url(target_node.remote)

        # Run integrity checks: ensure `revision` is equivalent to the current
        # revision for `change_id`.
        for change_info in props.changes:
            change_details = get_change_details(api, gerrit_host, change_info.change_id)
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

    @dataclass
    class PendingPush:
        project: str
        path: config_types.Path
        step_name: str
        refs: list[str]
        atomic: bool = True
        infra_step: bool = True

    pending_pushes: list[PendingPush] = []

    with (
        api.step.nest(f"apply {pluralize('cherry-pick', len(props.changes))}"),
        api.context(cwd=target_node.path),
    ):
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
        new_revision = api.git.get_hash()
        # Push the cherry-pick on its own even if the target is the integration
        # repo itself, rather than folding it into the release push. The
        # release builder lacks "Forge Author" permission on release tags, so
        # Gerrit rejects a tag pointing to a new commit authored by someone
        # else. In build 8665502989695051201 Gerrit still accepted the branch
        # update despite the push being atomic, leaving an untagged release
        # branch HEAD that broke all subsequent cherry-picks.
        pending_pushes.append(
            PendingPush(
                project=target_node.name,
                path=target_node.path,
                step_name=f"push {target_node.name}",
                refs=[f"HEAD:refs/heads/{props.target_branch}"],
                atomic=False,
                infra_step=False,
            )
        )

    target_host = urlparse(api.sso.sso_to_https(target_node.remote)).hostname

    def should_redact(parent_node: jiri_module.API.Project) -> bool:
        if not props.public_hosts and not props.internal_hosts:
            return False
        parent_host = urlparse(api.sso.sso_to_https(parent_node.remote)).hostname
        if parent_host in props.internal_hosts:
            return False
        return (
            target_host not in props.public_hosts
            or target_node.name in TEST_REDACT_PROJECTS
        )

    def commit_pin_update(
        child_node: jiri_module.API.Project,
        rev: str,
    ) -> None:
        assert child_node.pin is not None
        parent_node = projects[child_node.pin.parent]
        short_rev = api.release.shorten_revision(rev)
        if should_redact(parent_node):
            commit_message = (
                f"Update {child_node.name} to {short_rev} after cherry-pick"
            )
        else:
            urls = ", ".join(c.change_url for c in props.changes)
            commit_message = (
                f"Update {child_node.name} to {short_rev} after cherry-pick {urls}"
                + "\n\n"
                + "\n\n".join(commit_msgs)
            )
        with api.context(cwd=parent_node.path):
            api.jiri.update_pin(child_node, rev)
            api.git.commit(
                message=api.release.format_commit_message(commit_message),
                all_tracked=True,
            )

    # Prepare pin updates up intermediate parent repositories (e.g. leaf ->
    # vendor/foo -> fuchsia) before updating the root integration repository.
    curr = target_node
    while curr.pin is not None and projects[curr.pin.parent].pin is not None:
        parent_node = projects[curr.pin.parent]
        with (
            api.context(cwd=parent_node.path),
            api.step.nest(f"update {parent_node.name}"),
        ):
            commit_pin_update(curr, new_revision)
            with api.context(infra_steps=True):
                new_revision = api.git.get_hash()
        pending_pushes.append(
            PendingPush(
                project=parent_node.name,
                path=parent_node.path,
                step_name=f"push roll into {parent_node.name}",
                refs=[f"HEAD:refs/heads/{props.target_branch}"],
            )
        )
        curr = parent_node

    # Prepare pin update and release tag in integration before pushing any repo.
    with (
        api.context(cwd=integration_root),
        api.step.nest("update integration"),
    ):
        if curr.pin is not None:
            assert curr.pin.parent == repo.project
            commit_pin_update(curr, new_revision)
        with api.context(infra_steps=True):
            release_revision = api.git.get_hash()
            api.git.tag(release_version.tag_name, step_name="tag release")
        pending_pushes.append(
            PendingPush(
                project=repo.project,
                path=integration_root,
                step_name="push release",
                refs=[
                    f"HEAD:refs/heads/{props.target_branch}",
                    f"refs/tags/{release_version.tag_name}",
                ],
            )
        )

    with api.step.nest("push changes") as presentation:
        for i, pending in enumerate(pending_pushes):
            try:
                with api.context(cwd=pending.path, infra_steps=pending.infra_step):
                    api.git.push(
                        step_name=pending.step_name,
                        refs=pending.refs,
                        atomic=pending.atomic,
                        dryrun=props.dryrun,
                    )
            except api.step.StepFailure as e:
                reason = e.reason or str(e)
                if i == 0:
                    msg = f"Failed to submit cherry-pick: {reason}"
                elif target_node.pin is None:
                    # The only push left after the cherry-pick is the release
                    # tag, so there's nothing to roll.
                    msg = (
                        f"Cherry-pick landed on `{props.target_branch}`, but "
                        f"pushing release tag `{release_version.tag_name}` "
                        f"failed. Do not retry this cherry-pick; the tag needs "
                        f"to be created manually: {reason}"
                    )
                else:
                    pushed = ", ".join(f"`{p.project}`" for p in pending_pushes[:i])
                    remaining = ", ".join(f"`{p.project}`" for p in pending_pushes[i:])
                    msg = (
                        f"Cherry-pick landed on `{props.target_branch}` in {pushed}, "
                        f"but `{pending.step_name}` into `{pending.project}` failed "
                        f"(unrolled: {remaining}). Do not retry this cherry-pick; "
                        f"the release branch needs a manual roll: {reason}"
                    )
                for change_info in props.changes:
                    comment_on_failure(
                        api,
                        gerrit_host,
                        change_info,
                        change_details_map[change_info.change_id],
                        msg,
                    )
                raise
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


def get_change_details(api: DEPS, gerrit_host: str, change_id: str) -> dict[str, Any]:
    return api.gerrit.change_details(
        name="get change details",
        change_id=change_id,
        host=gerrit_host,
        query_params=["CURRENT_REVISION", "MESSAGES"],
        test_data=cast(recipe_test_api.RecipeTestApi, api.json.test_api).output(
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
        proto_kwargs: dict[str, Any] = {k: v for k, v in props.items() if v is not None}
        return api.properties(InputProperties(**proto_kwargs))

    default_project_pins = api.jiri.project_pins(
        [
            {
                "name": "bar-integration",
                "path": "[START_DIR]/fuchsia/bar-integration",
                "remote": "sso://fuchsia/bar-integration",
            },
            {
                "name": "fuchsia",
                "path": "[START_DIR]/fuchsia",
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "gerrit_host": "",
                "pin": {
                    "parent": "bar-integration",
                    "manifest": "fuchsia/stem",
                    "is_import": True,
                },
            },
            {
                "name": default_target_project,
                "path": f"[START_DIR]/fuchsia/{default_target_project}",
                "remote": "https://fuchsia.googlesource.com/test-project",
                "pin": {
                    "parent": "bar-integration",
                    "manifest": "fuchsia/manifest",
                    "is_import": False,
                },
            },
            {
                "name": "infra/recipes",
                "path": "[START_DIR]/fuchsia/infra/recipes",
                "remote": "https://fuchsia.googlesource.com/infra/recipes",
                "pin": {
                    "parent": "bar-integration",
                    "manifest": "infra/recipes",
                    "is_import": False,
                },
            },
        ],
        step_name="get project info.resolve project pins",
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
        + api.jiri.project_pins(
            [
                {
                    "name": "bar-integration",
                    "path": "[START_DIR]/fuchsia/bar-integration",
                    "remote": "sso://fuchsia/bar-integration",
                }
            ],
            step_name="get project info.resolve project pins",
        )
    )

    # Multiple projects with the target remote isn't the change author's fault,
    # so don't blame them.
    yield (
        api.test("ambiguous_project_input", status="FAILURE")
        + properties(target_project="does-not-exist")
        + branch_version
        + version_does_not_exist
        + api.jiri.project_pins(
            [
                {
                    "name": name,
                    "path": f"[START_DIR]/fuchsia/{name}",
                    "remote": "https://fuchsia.googlesource.com/test-project",
                }
                for name in ("a", "b")
            ],
            step_name="get project info.resolve project pins",
        )
        + api.post_process(
            post_process.DoesNotRun, "get project info.comment on CL Ia123b"
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("failed_integrity_check", status="FAILURE")
        + properties(
            changes=[{"revision": "notcurrent", "change_id": "Ia123b"}],
        )
        + branch_version
        + version_does_not_exist
        + default_project_pins
    )

    yield (
        api.test("cherry_pick")
        + properties(downstream_builders=["a/b/c"])
        + branch_version
        + version_does_not_exist
        + default_project_pins
    )

    yield (
        api.test("integration_mapping")
        + properties(
            target_project="bar-integration",
            target_remote="https://fuchsia.googlesource.com/bar-integration",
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
        + default_project_pins
        + api.post_process(
            post_process.MustRun,
            "using integration repo https://fuchsia.googlesource.com/bar-integration",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "update integration.jiri edit",
        )
        + api.post_process(
            post_process.MustRun,
            "push changes.push bar-integration",
        )
    )

    yield (
        api.test("cherry_pick_into_fuchsia")
        + properties()
        + branch_version
        + version_does_not_exist
        + api.jiri.project_pins(
            [
                {
                    "name": "bar-integration",
                    "path": "[START_DIR]/fuchsia/bar-integration",
                    "remote": "sso://fuchsia/bar-integration",
                },
                {
                    "name": "fuchsia",
                    "path": "[START_DIR]/fuchsia",
                    "remote": "https://fuchsia.googlesource.com/fuchsia",
                    "pin": {
                        "parent": "bar-integration",
                        "manifest": "fuchsia/stem",
                        "is_import": True,
                    },
                },
                {
                    "name": "project/test-project",
                    "path": "[START_DIR]/test-project",
                    "remote": "https://fuchsia.googlesource.com/test-project",
                    "pin": {
                        "parent": "fuchsia",
                        "manifest": "manifests/test-project",
                        "is_import": False,
                    },
                },
            ],
            step_name="get project info.resolve project pins",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update fuchsia.jiri edit",
            [
                "-project",
                "project/test-project=deadbeef",
                "[START_DIR]/fuchsia/manifests/test-project",
            ],
        )
        + api.post_process(
            post_process.MustRun,
            "push changes.push project/test-project",
        )
        + api.post_process(
            post_process.MustRun,
            "push changes.push roll into fuchsia",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update integration.jiri edit",
            [
                "-import",
                "fuchsia=deadbeef",
                "[START_DIR]/fuchsia/bar-integration/fuchsia/stem",
            ],
        )
    )

    yield (
        api.test("cherry_pick_second_order")
        + properties(
            target_project="petal/foo",
            target_remote="https://internal.googlesource.com/petal/foo",
            public_hosts=["fuchsia.googlesource.com"],
            internal_hosts=["internal.googlesource.com"],
        )
        + branch_version
        + version_does_not_exist
        + api.step_data(
            "apply 1 cherry-pick.Ia123b.get commit msg",
            api.raw_io.stream_output_text("secret petal message"),
        )
        + api.jiri.project_pins(
            [
                {
                    "name": "bar-integration",
                    "path": "[START_DIR]/fuchsia/bar-integration",
                    "remote": "sso://internal/bar-integration",
                },
                {
                    "name": "fuchsia",
                    "path": "[START_DIR]/fuchsia",
                    "remote": "https://fuchsia.googlesource.com/fuchsia",
                    "pin": {
                        "parent": "bar-integration",
                        "manifest": "fuchsia/stem",
                        "is_import": True,
                    },
                },
                {
                    "name": "vendor/foo",
                    "path": "[START_DIR]/fuchsia/vendor/foo",
                    "remote": "sso://internal/vendor/foo",
                    "pin": {
                        "parent": "fuchsia",
                        "manifest": "manifests/platform",
                        "is_import": True,
                    },
                },
                {
                    "name": "petal/foo",
                    "path": "[START_DIR]/fuchsia/vendor/foo/third_party/foo",
                    "remote": "sso://internal/petal/foo",
                    "gerrit_host": "https://internal-review.googlesource.com",
                    "pin": {
                        "parent": "vendor/foo",
                        "manifest": "manifests/third_party/all",
                        "is_import": False,
                    },
                },
            ],
            step_name="get project info.resolve project pins",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update vendor/foo.jiri edit",
            [
                "-project",
                "petal/foo=deadbeef",
                "[START_DIR]/fuchsia/vendor/foo/manifests/third_party/all",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update vendor/foo.git commit",
            [
                "-m",
                "[release] Update petal/foo to deadbeef after cherry-pick "
                "https://internal-review.googlesource.com/c/petal/foo/+/Ia123b\n\n"
                "secret petal message\n\n"
                "Release-Operation-Build: https://cr-buildbucket.appspot.com/build/0",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update fuchsia.jiri edit",
            [
                "-import",
                "vendor/foo=deadbeef",
                "[START_DIR]/fuchsia/manifests/platform",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update fuchsia.git commit",
            [
                "-m",
                "[release] Update vendor/foo to deadbeef after cherry-pick\n\n"
                "Release-Operation-Build: https://cr-buildbucket.appspot.com/build/0",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update integration.jiri edit",
            [
                "-import",
                "fuchsia=deadbeef",
                "[START_DIR]/fuchsia/bar-integration/fuchsia/stem",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update integration.git commit",
            [
                "-m",
                "[release] Update fuchsia to deadbeef after cherry-pick "
                "https://internal-review.googlesource.com/c/petal/foo/+/Ia123b\n\n"
                "secret petal message\n\n"
                "Release-Operation-Build: https://cr-buildbucket.appspot.com/build/0",
            ],
        )
        + api.post_process(
            post_process.MustRun,
            "push changes.push petal/foo",
        )
        + api.post_process(
            post_process.MustRun,
            "push changes.push roll into vendor/foo",
        )
        + api.post_process(
            post_process.MustRun,
            "push changes.push roll into fuchsia",
        )
        + api.post_process(
            post_process.MustRun,
            "push changes.push release",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("cherry_pick_luci_go_redacted")
        + properties(
            target_project="third_party/luci-go",
            target_remote="https://fuchsia.googlesource.com/third_party/luci-go",
            public_hosts=["fuchsia.googlesource.com"],
            internal_hosts=["internal.googlesource.com"],
        )
        + branch_version
        + version_does_not_exist
        + api.step_data(
            "apply 1 cherry-pick.Ia123b.get commit msg",
            api.raw_io.stream_output_text("luci-go commit message"),
        )
        + api.jiri.project_pins(
            [
                {
                    "name": "bar-integration",
                    "path": "[START_DIR]/fuchsia/bar-integration",
                    "remote": "sso://internal/bar-integration",
                },
                {
                    "name": "fuchsia",
                    "path": "[START_DIR]/fuchsia",
                    "remote": "https://fuchsia.googlesource.com/fuchsia",
                    "pin": {
                        "parent": "bar-integration",
                        "manifest": "fuchsia/stem",
                        "is_import": True,
                    },
                },
                {
                    "name": "third_party/luci-go",
                    "path": "[START_DIR]/fuchsia/third_party/luci-go",
                    "remote": "https://fuchsia.googlesource.com/third_party/luci-go",
                    "pin": {
                        "parent": "fuchsia",
                        "manifest": "manifests/third_party/all",
                        "is_import": False,
                    },
                },
            ],
            step_name="get project info.resolve project pins",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update fuchsia.git commit",
            [
                "-m",
                "[release] Update third_party/luci-go to deadbeef after cherry-pick\n\n"
                "Release-Operation-Build: https://cr-buildbucket.appspot.com/build/0",
            ],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "update integration.git commit",
            [
                "-m",
                "[release] Update fuchsia to deadbeef after cherry-pick "
                "https://fuchsia-review.googlesource.com/c/third_party/luci-go/+/Ia123b\n\n"
                "luci-go commit message\n\n"
                "Release-Operation-Build: https://cr-buildbucket.appspot.com/build/0",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("cherry_pick_recipes")
        + properties(
            target_project="infra/recipes",
            target_remote="https://fuchsia.googlesource.com/infra/recipes",
        )
        + branch_version
        + version_does_not_exist
        + default_project_pins
    )

    yield (
        api.test("merge_conflict", status="FAILURE")
        + properties()
        + branch_version
        + version_does_not_exist
        + default_project_pins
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
        + default_project_pins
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
        + default_project_pins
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
        + default_project_pins
        + api.step_data("push changes.push test-project", retcode=1)
        + api.post_process(
            post_process.MustRun,
            "push changes.comment on CL Ia123b failure",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "push changes.push release",
        )
    )

    yield (
        api.test("roll_push_failure", status="INFRA_FAILURE")
        + properties(public_hosts=["fuchsia.googlesource.com"])
        + branch_version
        + version_does_not_exist
        + api.jiri.project_pins(
            [
                {
                    "name": "bar-integration",
                    "path": "[START_DIR]/fuchsia/bar-integration",
                    "remote": "sso://fuchsia/bar-integration",
                },
                {
                    "name": "fuchsia",
                    "path": "[START_DIR]/fuchsia",
                    "remote": "https://fuchsia.googlesource.com/fuchsia",
                    "pin": {
                        "parent": "bar-integration",
                        "manifest": "fuchsia/stem",
                        "is_import": True,
                    },
                },
                {
                    "name": "project/test-project",
                    "path": "[START_DIR]/test-project",
                    "remote": "https://fuchsia.googlesource.com/test-project",
                    "pin": {
                        "parent": "fuchsia",
                        "manifest": "manifests/test-project",
                        "is_import": False,
                    },
                },
            ],
            step_name="get project info.resolve project pins",
        )
        + api.step_data("push changes.push roll into fuchsia", retcode=1)
        + api.post_process(
            post_process.StepCommandRE,
            "push changes.comment on CL Ia123b failure",
            [
                ".*",
                "set-review",
                "-host",
                ".*",
                "-input",
                r".*Cherry-pick landed on `releases/targetbranch` in "
                r"`project/test-project`, but `push roll into fuchsia` into "
                r"`fuchsia` failed \(unrolled: `fuchsia`, `bar-integration`\)\. "
                r"Do not retry this cherry-pick; the release branch needs a "
                r"manual roll:.*",
                "-output",
                ".*",
            ],
        )
        + api.post_process(
            post_process.DoesNotRun,
            "push changes.push release",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Cherry-picking a CL in the integration repo itself lands it on the
    # branch before the release tag push, which then fails.
    yield (
        api.test("integration_tag_push_failure", status="INFRA_FAILURE")
        + properties(
            target_project="bar-integration",
            target_remote="https://fuchsia.googlesource.com/bar-integration",
        )
        + branch_version
        + version_does_not_exist
        + default_project_pins
        + api.step_data("push changes.push release", retcode=1)
        + api.post_process(
            post_process.StepCommandRE,
            "push changes.comment on CL Ia123b failure",
            [
                ".*",
                "set-review",
                "-host",
                ".*",
                "-input",
                r".*Cherry-pick landed on `releases/targetbranch`, but pushing "
                r"release tag `releases/0\.20200101\.0\.2` failed\. Do not "
                r"retry this cherry-pick; the tag needs to be created "
                r"manually:.*",
                "-output",
                ".*",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("fuchsia_dot_git")
        + properties(
            target_project="fuchsia",
            target_remote="https://fuchsia.googlesource.com/fuchsia",
        )
        + branch_version
        + version_does_not_exist
        + default_project_pins
        + api.post_process(
            post_process.StepCommandContains,
            "update integration.jiri edit",
            [
                "-import",
                "fuchsia=deadbeef",
                "[START_DIR]/fuchsia/bar-integration/fuchsia/stem",
            ],
        )
    )
