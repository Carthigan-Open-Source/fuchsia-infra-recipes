# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Apply a tagged, empty commit to an integration.git release branch.

The tag increments the candidate version at branch HEAD, i.e. if branch HEAD is
A.B.C.D, then the new tag is A.B.C.D+1.

This recipe can be used to activate LUCI schedulers watching release refs in
Gitiles e.g. to retry failed builds free of side-effects (unlike cherry-picks).

Options
  - Dryrun: Run recipe without modifying anything remotely.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.release.increment_version import InputProperties

from RECIPE_MODULES.fuchsia import (
    git as git_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
    release as release_module,
    sso as sso_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    git: git_module.API
    git_checkout: git_checkout_module.API
    raw_result: raw_result_module.API
    release: release_module.API
    sso: sso_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    release: release_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    with api.step.nest("check inputs"):
        if not props.remote:
            api.step.empty(
                "missing remote input",
                step_text="`remote` must be specified",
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
                step_text='`target_branch` must start with "releases"',
                status=api.step.FAILURE,
            )
        https_remote = api.sso.sso_to_https(props.remote)
        revision = api.git.get_remote_branch_head(
            step_name="get target branch HEAD",
            url=https_remote,
            branch=props.target_branch,
        )
        if not revision:
            api.step.empty(
                "target branch does not exist",
                step_text=f"target branch {props.target_branch} does not exist",
                status=api.step.FAILURE,
            )

    checkout_root, _ = api.git_checkout(
        https_remote,
        revision=revision,
        cache=False,
        step_name="checkout base revision",
    )

    with api.step.nest("resolve release version"):
        candidate_version_increment = props.candidate_version_increment
        release_version = api.release.get_next_candidate_version(
            ref=revision,
            repo_path=checkout_root,
            candidate_version_increment=candidate_version_increment,
        )
        assert release_version is not None
        if api.git.get_remote_tag(url=https_remote, tag=release_version.tag_name):
            api.step.empty(
                "release version conflict",
                step_text=(
                    f"attempting increment would conflict with existing version {release_version.tag_name}, indicating source revision {revision} has already moved forward"
                ),
                status=api.step.FAILURE,
            )

    with (
        api.context(cwd=checkout_root),
        api.step.nest("create release version") as presentation,
    ):
        commit_message = api.release.format_commit_message(
            f"Increment release version to {release_version}",
            footers=[f"Bug: {props.bug}"],
        )
        api.git.commit(
            step_name="create empty commit",
            message=commit_message,
            allow_empty=True,
        )
        api.git.tag(
            step_name="tag release",
            name=str(release_version.tag_name),
        )
        api.git.push(
            step_name="push release",
            refs=[
                f"HEAD:refs/heads/{props.target_branch}",
                f"refs/tags/{release_version.tag_name}",
            ],
            atomic=True,
            dryrun=props.dryrun,
        )
        release_revision = api.git.get_hash()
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


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    default_branch = "releases/targetbranch"
    default_remote = "sso://fuchsia/integration"
    default_bug = "123456"
    empty_output = api.raw_io.stream_output_text("")

    yield api.test("missing_remote_input", status="FAILURE")
    yield (
        api.test("missing_bug_input", status="FAILURE")
        + api.properties(
            InputProperties(
                remote=default_remote,
            )
        )
    )
    yield (
        api.test("invalid_branch_input", status="FAILURE")
        + api.properties(
            InputProperties(
                target_branch="invalidbranch",
                remote=default_remote,
                bug=default_bug,
            )
        )
    )
    yield (
        api.test("branch_does_not_exist", status="FAILURE")
        + api.properties(
            InputProperties(
                target_branch=default_branch,
                remote=default_remote,
                bug=default_bug,
            )
        )
        + api.step_data(
            "check inputs.get target branch HEAD",
            empty_output,
        )
    )
    yield (
        api.test("release_version_conflict", status="FAILURE")
        + api.properties(
            InputProperties(
                target_branch=default_branch,
                remote=default_remote,
                bug=default_bug,
            )
        )
        + api.release.ref_to_release_version(
            "releases/0.20200102.0.1",
            nesting="resolve release version",
        )
    )
    yield (
        api.test("increment_version")
        + api.properties(
            InputProperties(
                target_branch=default_branch,
                remote=default_remote,
                bug=default_bug,
                downstream_builders=["a/b/c"],
            )
        )
        + api.release.ref_to_release_version(
            "releases/0.20200102.0.1",
            nesting="resolve release version",
        )
        + api.step_data(
            "resolve release version.get remote tag",
            empty_output,
        )
    )
