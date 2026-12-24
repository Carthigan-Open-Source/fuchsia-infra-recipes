# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Snap an integration.git release branch.

Branching Modes
  - Revision: Snap the branch to a specific revision.
  - LKGR: Snap the branch using the LKGR of a set of builders.
  - Branch: Snap the branch to another branch.

Options
  - Experimental: Snap the branch using the "add track" feature.
      See release/api.py for more details.
  - Rollback: Enable rolling back to a previous candidate version.
  - Dryrun: Run recipe without modifying anything remotely.
"""

from __future__ import annotations

import graphlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from urllib.parse import urlparse

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.release.snap_branch import InputProperties

from RECIPE_MODULES.fuchsia import (
    artifact_versioning as artifact_versioning_module,
    checkout as checkout_module,
    git as git_module,
    git_checkout as git_checkout_module,
    jiri as jiri_module,
    lkg as lkg_module,
    raw_result as raw_result_module,
    release as release_module,
    sso as sso_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    file as file_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifact_versioning: artifact_versioning_module.API
    checkout: checkout_module.API
    context: context_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    jiri: jiri_module.API
    lkg: lkg_module.API
    raw_result: raw_result_module.API
    release: release_module.API
    sso: sso_module.API
    step: step_module.API
    time: time_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    file: file_module.TEST_API
    jiri: jiri_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    release: release_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    with api.step.nest("check inputs"):
        if not (
            bool(props.revision) ^ bool(props.lkg_builders) ^ bool(props.source_branch)
        ):
            return RawResult(
                summary_markdown="must specify exactly one of `revision`, "
                "`lkg_builders`, or `source_branch`",
                status=common_pb2.FAILURE,
            )
        if not api.release.validate_branch(props.target_branch):
            return RawResult(
                summary_markdown='`target_branch` must start with "releases/"',
                status=common_pb2.FAILURE,
            )
        # Assert target branch exists remotely.
        https_remote = api.sso.sso_to_https(props.remote)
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

    # Resolve revision from one of `revision`, `lkg_builders`, or `source_branch`.
    with api.step.nest("resolve source revision"):
        revision = props.revision
        if props.lkg_builders:
            revision = api.lkg.revision(
                step_name="get last-known-good revision",
                builders=props.lkg_builders,
                test_data="lkgrevision",
            )
        elif props.source_branch:
            with api.context(infra_steps=True):
                revision = api.git.get_remote_branch_head(
                    step_name="get source branch HEAD",
                    url=https_remote,
                    branch=props.source_branch,
                )
        if revision == branch_revision:
            return RawResult(
                summary_markdown=(
                    f"resolved snap revision {revision} is already current "
                    f"revision on {props.target_branch}"
                ),
                status=common_pb2.FAILURE,
            )

    checkout = api.checkout.fuchsia_with_options(
        build_input=build_pb2.Build.Input(
            gitiles_commit=common_pb2.GitilesCommit(
                id=revision,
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
    integration_root = checkout.project_path(props.project)

    with api.context(cwd=integration_root, infra_steps=True):
        # Ensure tags are up-to-date.
        api.git.fetch("origin", tags=True, refspec=props.target_branch)

    with api.step.nest("resolve release version"):
        candidate_version_increment = props.candidate_version_increment
        if props.rollback:
            with api.step.nest("check rollback inputs"):
                with api.context(infra_steps=True):
                    rollback_version = api.release.ref_to_release_version(
                        ref=revision, repo_path=integration_root
                    )
                    branch_version = api.release.ref_to_release_version(
                        ref=f"origin/{props.target_branch}",
                        repo_path=integration_root,
                    )
                assert rollback_version is not None
                assert branch_version is not None
                # Ensure the target revision is a previous candidate version of
                # target branch's HEAD.
                if (
                    rollback_version.major != branch_version.major
                    or rollback_version.date != branch_version.date
                    or rollback_version.release != branch_version.release
                    or rollback_version.candidate >= branch_version.candidate
                ):
                    return RawResult(
                        summary_markdown="cannot rollback to non-previous "
                        "candidate version: rollback version %s is not a "
                        "previous candidate version of %s's HEAD, %s"
                        % (
                            rollback_version.tag_name,
                            props.target_branch,
                            branch_version.tag_name,
                        ),
                        status=common_pb2.FAILURE,
                    )
                previous_version = rollback_version
                # Resolve the new release version, which is the next candidate
                # version on the branch.
                release_version = api.release.get_next_candidate_version(
                    ref=f"origin/{props.target_branch}",
                    add_track=props.add_track,
                    candidate_version_increment=candidate_version_increment,
                    repo_path=integration_root,
                )
                assert release_version is not None
        else:
            # If there are existing candidates on the target revision, then get
            # the next candidate version.
            release_version = api.release.get_next_candidate_version(
                ref=revision,
                add_track=props.add_track,
                candidate_version_increment=candidate_version_increment,
                repo_path=integration_root,
            )
            # The previous version will then be the existing version candidate
            # associated with `revision`.
            if release_version:
                previous_version = api.release.ref_to_release_version(
                    ref=revision,
                    repo_path=integration_root,
                )
            # Otherwise, get the next release version. This means that the
            # target revision has no release history, and is almost certainly
            # from the main branch.
            else:
                # Look at origin, since target branch will not have a local copy
                # at this point.
                release_version = api.release.get_next_release_version(
                    ref=f"origin/{props.target_branch}",
                    date=api.time.utcnow().date().strftime("%Y%m%d"),
                    repo_path=integration_root,
                    candidate_version_increment=candidate_version_increment,
                    release_version_initialization=props.release_version_initialization,
                )
                # Get the release tag associated with the tip of `target_branch`
                # as `previous_version`.
                #
                # It should be safe to assume that the tip of `target_branch`
                # will have a release tag because:
                # 1. This codepath is only reached when snapping commits without
                #    an existing associated release version.
                # 2. Snapping commits not associated with existing release
                #    versions is only done on the canary target branches,
                #    (not teamfood or f-branches), which are performed by our
                #    `[*-]integration-snap-canary-auto` builders.
                # 3. The tip of canary branches will always have a release tag.
                #
                # An coherence-check below asserts the assumption above is
                # correct, and that the relative ordering of `previous_version`
                # and `release_version` is correct.
                previous_version = api.release.ref_to_release_version(
                    ref=f"origin/{props.target_branch}",
                    repo_path=integration_root,
                )

        if api.git.get_remote_tag(url=https_remote, tag=release_version.tag_name):
            return RawResult(
                summary_markdown=(
                    f"release version conflict: attempting snap would conflict "
                    f"with existing tag {release_version.tag_name}, indicating "
                    f"source revision {revision} has already moved forward"
                ),
                status=common_pb2.FAILURE,
            )
        if props.must_match_milestone:
            head_checkout, _ = api.git_checkout(
                https_remote,
                revision=revision,
                cache=False,
            )
            # If the resolved release version's milestone number is not equal
            # to the milestone number at HEAD, do nothing.
            with api.step.nest("check milestone match"):
                if release_version.major != api.release.get_major_number(head_checkout):
                    return RawResult(
                        summary_markdown="skipping snap: milestone numbers do "
                        "not match",
                        status=common_pb2.SUCCESS,
                    )

        # Coherence check: Assert that `previous_version` is resolved and is an
        # ancestor of (or the same commit as) the `revision` to-be-snapped.
        #
        # This can fail if we're trying to snap backwards to an older commit
        # without using `props.rollback`, ensuring better quality of versioning
        # history reported to the upstream artifact versioning server -- infra
        # should never report that a `previous_version` comes before the new
        # `release_version` if it's not actually the case.
        #
        # The following edge cases are accounted for:
        #  1. `api.git.is_ancestor()` is True for cases where the commit snapped
        #      by `previous_version` is the same commit as `revision`, which can
        #      happen in `props.rollback` cases.
        #  2. `previous_version` being a back-to-back release (snapping zero
        #     commits on top of its own parent release) is handled by the fact
        #     that release commits never have parent release commits in their
        #     ancestor chain -- previous release info is instead embedded within
        #     the merge info of any release commits.
        if not previous_version:
            raise api.step.InfraFailure(
                f"Unable to find the release version directly preceeding {revision}"
                + f" (the tip of {props.target_branch} may need a release tag)."
            )
        with api.context(cwd=integration_root):
            if not api.git.is_ancestor(
                commit_1=f"{previous_version.tag_name}^",
                commit_2=revision,
            ):
                raise api.step.InfraFailure(
                    f"Snapping to a commit ({revision}) older than the current "
                    + f"release of {previous_version.tag_name} is only allowed if "
                    + "`props.rollback = True`."
                )

    with api.step.nest("snap integration"), api.context(infra_steps=True):
        # If the source revision has an associated release version, add it
        # to the commit message.
        source_version = api.release.ref_to_release_version(
            ref=revision,
            repo_path=integration_root,
        )
        maybe_equal_revision = ""
        if source_version:
            maybe_equal_revision = f" (equal to {source_version})"
        # Snap to target revision.
        api.git.snap_branch(
            snap_ref=revision,
            branch=props.target_branch,
            message=api.release.format_commit_message(
                f"Snap to {revision}{maybe_equal_revision}"
            ),
            path=integration_root,
            push=False,
        )

    if props.projects_to_snap:
        with api.step.nest("snap projects"), api.context(infra_steps=True):
            snap_projects(
                api=api,
                target_branch=props.target_branch,
                checkout_root=checkout.root_dir,
                projects_to_snap=props.projects_to_snap,
                dryrun=props.dryrun,
            )

    with (
        api.context(cwd=integration_root, infra_steps=True),
        api.step.nest("push integration") as presentation,
    ):
        release_revision = api.git.get_hash()
        # Tag the snap commit.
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

    # It's better report versioning to the upstream server after actually
    # snapping, since the failure mode of <snapping, failing to report> is
    # better than the failure mode of <reporting, failing to snap> which may
    # cause subsequent retry-snaps using the same `release_version` to fail.
    api.artifact_versioning.register_version(
        repository="fuchsia",
        previous_version=str(previous_version) if previous_version else None,
        version=str(release_version),
        dryrun=props.dryrun,
    )

    if not props.dryrun and props.downstream_builders:
        api.release.lookup_builds(
            builders=props.downstream_builders,
            revision=release_revision,
            remote=https_remote,
        )


def snap_projects(
    api: DEPS,
    target_branch: str,
    checkout_root: config_types.Path,
    projects_to_snap: Sequence[str],
    dryrun: bool,
) -> None:
    """Snap project branches to their global integration revisions, reconcile
    manifest pins in topological order, and push the snapped branches.

    Repos where `target_branch` does not exist on the remote are skipped.

    Args:
        api: Recipe API object.
        target_branch: Branch to snap to.
        checkout_root: Path including all project checkouts.
        projects_to_snap: Names of Jiri projects to snap (in any order).
        dryrun: Whether to dry-run git pushes.
    """
    projects = api.jiri.project_pins(checkout_root)
    to_snap = set(projects_to_snap)
    missing = sorted(to_snap - set(projects))
    if missing:
        raise api.step.InfraFailure(
            f"projects_to_snap entries not found in checkout: {', '.join(missing)}"
        )

    # Order leaves-first so children update their parent's manifest before the
    # parent's own HEAD is read and pinned into its parent.
    sorter: graphlib.TopologicalSorter[jiri_module.API.Project] = (
        graphlib.TopologicalSorter()
    )
    for proj in sorted(projects.values(), key=lambda p: p.name):
        sorter.add(proj)
        if proj.pin is not None:
            sorter.add(projects[proj.pin.parent], proj)

    snapped_repos = []
    for node in sorter.static_order():
        if node.pin is None or node.name not in to_snap:
            continue
        if not api.git.get_remote_branch_head(
            step_name=f"get {node.name} branch HEAD",
            url=api.sso.sso_to_https(node.remote),
            branch=target_branch,
        ):
            continue
        api.git.snap_branch(
            step_name=f"snap {node.name}",
            snap_ref=node.revision,
            branch=target_branch,
            message=api.release.format_commit_message(
                f"Snap to {api.release.shorten_revision(node.revision)}"
            ),
            path=node.path,
            push=False,
        )
        snapped_repos.append(node)

    # Now that all repos have been snapped to their target trees, walk them in
    # topological order (children before parents). If a repo's HEAD changed from
    # the revision originally pinned by Jiri, update its pin in the parent
    # repo's manifest and squash that edit into the parent repo's snap commit
    # before the parent repo's own HEAD is read and pinned into *its* parent.
    with api.step.nest("reconcile pins"):
        for node in snapped_repos:
            with api.step.nest(node.name):
                with api.context(cwd=node.path):
                    new_revision = api.git.get_hash()
                if new_revision == node.revision:
                    continue

                assert node.pin is not None
                parent = projects[node.pin.parent]
                if parent.pin is not None and parent not in snapped_repos:
                    raise api.step.InfraFailure(
                        f"parent {parent.name} of snapped repo {node.name} was "
                        f"not snapped (missing from `projects_to_snap` or "
                        f"missing branch {target_branch})"
                    )
                with api.context(cwd=parent.path):
                    api.jiri.update_pin(node, new_revision)
                    api.git.add(
                        step_name=f"add {node.name} snap to {parent.name}",
                        add_all=True,
                    )
                    # It's safe to amend HEAD because the only scenario where we
                    # get here without an existing commit in our local client is
                    # if a subproject has changes but its parent doesn't, which
                    # shouldn't be possible: if the parent is the same as it was
                    # before the snap, then the child must be too, since we use
                    # the pin in the parent to fetch the child!
                    api.git.commit(
                        step_name=f"squash {node.name} snap into {parent.name}",
                        amend=True,
                        no_edit=True,
                    )

    for node in snapped_repos:
        with api.context(cwd=node.path):
            api.git.push(
                step_name=f"push {node.name}",
                refs=f"HEAD:refs/heads/{target_branch}",
                dryrun=dryrun,
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    default_revision = "foo"
    default_project = "integration"
    default_manifest = "integration"
    default_remote = "sso://fuchsia/integration"
    default_branch = "releases/targetbranch"
    default_project_pins = api.jiri.project_pins(
        [
            {
                "name": "integration",
                "path": "[START_DIR]/fuchsia/integration",
                "remote": "sso://fuchsia/integration",
                "revision": "integration_rev",
            },
            {
                "name": "fuchsia",
                "path": "[START_DIR]/local/path/to/fuchsia",
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "fuchsia_rev",
                "pin": {
                    "parent": "integration",
                    "manifest": "fuchsia/stem",
                    "is_import": True,
                },
            },
            {
                "name": "foo",
                "path": "[START_DIR]/local/path/to/foo",
                "remote": "https://fuchsia.googlesource.com/foo",
                "revision": "foo_rev",
                "pin": {
                    "parent": "fuchsia",
                    "manifest": "manifests/foo",
                    "is_import": True,
                },
            },
            {
                "name": "bar",
                "path": "[START_DIR]/local/path/to/bar",
                "remote": "https://fuchsia.googlesource.com/bar",
                "revision": "bar_rev",
                "pin": {
                    "parent": "foo",
                    "manifest": "manifests/bar",
                    "is_import": False,
                },
            },
        ],
        step_name="snap projects.resolve project pins",
    )
    empty_output = api.raw_io.stream_output_text("")
    branch_does_not_exist = api.step_data(
        "check inputs.get target branch HEAD",
        empty_output,
    )
    revision_has_no_release_history = api.release.ref_to_release_version(
        "",
        nesting="resolve release version",
        retcode=1,
    )
    remote_version_tag_does_not_exist = api.step_data(
        "resolve release version.get remote tag",
        empty_output,
    )
    source_version = api.release.ref_to_release_version(
        "releases/0.20200101.0.1",
        nesting="resolve release version",
    )
    rollback_source_version = api.release.ref_to_release_version(
        "releases/0.20200101.0.1",
        nesting="resolve release version.check rollback inputs",
    )
    rollback_branch_version = api.release.ref_to_release_version(
        "releases/0.20200101.0.2",
        nesting="resolve release version.check rollback inputs",
        rep=2,
    )
    invalid_rollback_branch_version = api.release.ref_to_release_version(
        "releases/0.20200101.1.1",
        nesting="resolve release version.check rollback inputs",
        rep=2,
    )
    rollback_target_version = api.release.ref_to_release_version(
        "releases/0.20200101.0.3",
        nesting="resolve release version.check rollback inputs",
        rep=3,
    )
    matching_source_version = api.release.ref_to_release_version(
        "releases/0.20200101.0.1",
        nesting="snap integration",
    )
    no_matching_source_version = api.release.ref_to_release_version(
        "",
        nesting="snap integration",
        retcode=1,
    )
    tip_of_target_branch_has_version = api.release.ref_to_release_version(
        "releases/0.20191231.9.9",
        nesting="resolve release version",
        rep=2,
    )
    source_version_is_previous_version = api.release.ref_to_release_version(
        "releases/0.20200101.0.1",
        nesting="resolve release version",
        rep=2,
    )
    tip_of_target_branch_has_no_version = api.release.ref_to_release_version(
        "",
        nesting="resolve release version",
        rep=2,
        retcode=1,
    )
    git_is_ancestor_check_failed = api.step_data(
        "resolve release version.is ancestor",
        retcode=1,
    )

    yield (
        api.test("mutually_exclusive_rev_input", status="FAILURE")
        + api.properties(
            InputProperties(
                revision=default_revision,
                lkg_builders=["project/bucket/builder"],
            )
        )
    )
    yield api.test("missing_rev_input", status="FAILURE")

    yield (
        api.test("invalid_target_branch_input", status="FAILURE")
        + api.properties(
            InputProperties(revision=default_revision, target_branch="invalidbranch")
        )
    )

    yield (
        api.test("branch_does_not_exist", status="FAILURE")
        + api.properties(
            InputProperties(revision=default_revision, target_branch=default_branch)
        )
        + branch_does_not_exist
    )

    # TODO(atyfto): Reduce duplication of properties across test cases.
    yield (
        api.test("release_version_conflict", status="FAILURE")
        + api.properties(
            InputProperties(
                revision=default_revision,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                target_branch=default_branch,
            )
        )
        + revision_has_no_release_history
    )

    # The recipe won't be able to determine the `previous_version` in this case.
    yield (
        api.test("target_branch_tip_has_no_release", status="INFRA_FAILURE")
        + api.properties(
            InputProperties(
                revision=default_revision,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                target_branch=default_branch,
            )
        )
        + revision_has_no_release_history
        + tip_of_target_branch_has_no_version
        + remote_version_tag_does_not_exist
    )

    # The `previous_version` identified by the release tag on the tip of
    # `target_branch` isn't actually a ancestor of `release_version`.
    yield (
        api.test(
            "previous_version_is_not_ancestor_of_release_version",
            status="INFRA_FAILURE",
        )
        + api.properties(
            InputProperties(
                revision=default_revision,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                target_branch=default_branch,
            )
        )
        + revision_has_no_release_history
        + tip_of_target_branch_has_version
        + remote_version_tag_does_not_exist
        + git_is_ancestor_check_failed
    )

    yield (
        api.test("revision_from_main")
        + api.properties(
            InputProperties(
                revision=default_revision,
                target_branch=default_branch,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                downstream_builders=["a/b/c"],
                projects_to_snap=["fuchsia", "foo", "bar"],
            )
        )
        + revision_has_no_release_history
        + tip_of_target_branch_has_version
        + remote_version_tag_does_not_exist
        + no_matching_source_version
        + default_project_pins
        + api.step_data(
            "snap projects.reconcile pins.bar.git rev-parse",
            api.raw_io.stream_output_text("bar_snapped"),
        )
        + api.step_data(
            "snap projects.reconcile pins.foo.git rev-parse",
            api.raw_io.stream_output_text("foo_snapped"),
        )
        + api.step_data(
            "snap projects.reconcile pins.fuchsia.git rev-parse",
            api.raw_io.stream_output_text("fuchsia_snapped"),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "snap projects.reconcile pins.bar.jiri edit",
            [
                "-project",
                "bar=bar_snapped",
                "[START_DIR]/local/path/to/foo/manifests/bar",
            ],
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.reconcile pins.bar.squash bar snap into foo",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "snap projects.reconcile pins.foo.jiri edit",
            [
                "-import",
                "foo=foo_snapped",
                "[START_DIR]/local/path/to/fuchsia/manifests/foo",
            ],
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.reconcile pins.foo.squash foo snap into fuchsia",
        )
        + api.post_process(
            post_process.StepCommandContains,
            "snap projects.reconcile pins.fuchsia.jiri edit",
            [
                "-import",
                "fuchsia=fuchsia_snapped",
                "[START_DIR]/fuchsia/integration/fuchsia/stem",
            ],
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.reconcile pins.fuchsia.squash fuchsia snap into integration",
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.push bar",
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.push foo",
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.push fuchsia",
        )
    )

    yield (
        api.test("rollback")
        + api.properties(
            InputProperties(
                revision=default_revision,
                target_branch=default_branch,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                rollback=True,
                projects_to_snap=["fuchsia", "foo", "bar"],
            )
        )
        + rollback_source_version
        + rollback_branch_version
        + rollback_target_version
        + remote_version_tag_does_not_exist
        + no_matching_source_version
        + default_project_pins
        + api.step_data(
            "snap projects.snap bar.git rev-parse",
            api.raw_io.stream_output_text("bar_rev"),
        )
        + api.step_data(
            "snap projects.reconcile pins.bar.git rev-parse",
            api.raw_io.stream_output_text("bar_rev"),
        )
        + api.step_data(
            "snap projects.reconcile pins.foo.git rev-parse",
            api.raw_io.stream_output_text("foo_snapped"),
        )
        + api.step_data(
            "snap projects.reconcile pins.fuchsia.git rev-parse",
            api.raw_io.stream_output_text("fuchsia_snapped"),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "snap projects.reconcile pins.bar.jiri edit",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "snap projects.reconcile pins.bar.squash bar snap into foo",
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.reconcile pins.foo.squash foo snap into fuchsia",
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.reconcile pins.fuchsia.squash fuchsia snap into integration",
        )
    )

    yield (
        api.test("invalid_rollback", status="FAILURE")
        + api.properties(
            InputProperties(
                revision=default_revision,
                target_branch=default_branch,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                rollback=True,
            )
        )
        + rollback_source_version
        + invalid_rollback_branch_version
    )

    yield (
        api.test("version_to_version")
        + api.properties(
            InputProperties(
                revision=default_revision,
                target_branch=default_branch,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                projects_to_snap=["fuchsia", "foo", "bar"],
            )
        )
        + source_version
        + source_version_is_previous_version
        + remote_version_tag_does_not_exist
        + matching_source_version
        + default_project_pins
        + api.step_data(
            "snap projects.get bar branch HEAD",
            empty_output,
        )
        + api.step_data(
            "snap projects.reconcile pins.foo.git rev-parse",
            api.raw_io.stream_output_text("foo_snapped"),
        )
        + api.step_data(
            "snap projects.reconcile pins.fuchsia.git rev-parse",
            api.raw_io.stream_output_text("fuchsia_snapped"),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "snap projects.snap bar",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "snap projects.reconcile pins.bar",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "snap projects.push bar",
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.reconcile pins.foo.squash foo snap into fuchsia",
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.reconcile pins.fuchsia.squash fuchsia snap into integration",
        )
    )
    yield (
        api.test("mismatched_milestones")
        + api.properties(
            InputProperties(
                lkg_builders=["project/bucket/builder"],
                target_branch=default_branch,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                must_match_milestone=True,
            )
        )
        + revision_has_no_release_history
        + remote_version_tag_does_not_exist
        + api.step_data(
            "resolve release version.check milestone match.get major number",
            api.file.read_text("1\n"),
        )
    )

    yield (
        api.test("noop_snap", status="FAILURE")
        + api.properties(
            InputProperties(
                source_branch="releases/sourcebranch",
                target_branch=default_branch,
            )
        )
    )

    yield (
        api.test("subset_projects_to_snap")
        + api.properties(
            InputProperties(
                revision=default_revision,
                target_branch=default_branch,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                projects_to_snap=["fuchsia"],
            )
        )
        + source_version
        + source_version_is_previous_version
        + remote_version_tag_does_not_exist
        + matching_source_version
        + default_project_pins
        + api.step_data(
            "snap projects.reconcile pins.fuchsia.git rev-parse",
            api.raw_io.stream_output_text("fuchsia_snapped"),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "snap projects.get foo branch HEAD",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "snap projects.get bar branch HEAD",
        )
        + api.post_process(
            post_process.MustRun,
            "snap projects.reconcile pins.fuchsia.squash fuchsia snap into integration",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("unknown_project_to_snap", status="INFRA_FAILURE")
        + api.properties(
            InputProperties(
                revision=default_revision,
                target_branch=default_branch,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                projects_to_snap=["nonexistent"],
            )
        )
        + source_version
        + source_version_is_previous_version
        + remote_version_tag_does_not_exist
        + matching_source_version
        + default_project_pins
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("unsnapped_parent_project", status="INFRA_FAILURE")
        + api.properties(
            InputProperties(
                revision=default_revision,
                target_branch=default_branch,
                project=default_project,
                manifest=default_manifest,
                remote=default_remote,
                projects_to_snap=["fuchsia", "bar"],
            )
        )
        + source_version
        + source_version_is_previous_version
        + remote_version_tag_does_not_exist
        + matching_source_version
        + default_project_pins
        + api.step_data(
            "snap projects.reconcile pins.bar.git rev-parse",
            api.raw_io.stream_output_text("bar_snapped"),
        )
        + api.post_process(post_process.DropExpectation)
    )
