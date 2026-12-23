# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Ensures compatibility branches exist for all supported API levels.

This recipe is triggered by commits that modify sdk/version_history.json.
It reads the file at the triggering commit to determine the complete set
of API levels currently in the "supported" phase.

It then queries the remote repository for all existing branches matching the
pattern "compat/<api_level>".

Finally, it creates calculates the difference and creates any missing
compatibility branches in the integration repository and all sub-projects
defined in the manifest. (These branches are intended for active development
and are pointed to the triggering commit.) This state-based approach
makes the recipe idempotent and self-healing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from urllib.parse import urlparse

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_engine.result import RawResult
from PB.recipes.fuchsia.release.create_compat_branch import InputProperties

from RECIPE_MODULES.fuchsia import (
    checkout as checkout_module,
    gerrit as gerrit_module,
    git as git_module,
    gitiles as gitiles_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
    sso as sso_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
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
    gitiles: gitiles_module.API
    jiri: jiri_module.API
    json: json_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    sso: sso_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    gitiles: gitiles_module.TEST_API
    jiri: jiri_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> RawResult | None:
    https_remote = api.sso.sso_to_https(props.remote)
    parsed_url = urlparse(https_remote)
    assert parsed_url.hostname
    project = parsed_url.path.strip("/")

    with api.step.nest("determine commit hash") as presentation:
        # We expect to be triggered by a CL landing, and we want to use its
        # commit ID for the new Compat branch.
        commit_hash = api.buildbucket.build.input.gitiles_commit.id
        # If we run from a cron job, there's no commit_hash, so we'll use main.
        if commit_hash:
            hash_source = "gitiles_commit id"
        else:
            hash_source = "main branch"
            commit_hash = api.git.get_remote_branch_head(
                step_name="get main branch HEAD",
                url=https_remote,
                branch="main",
            )
        presentation.step_text = f"source: {hash_source}"

    with api.step.nest("get supported API level numbers"):
        history_bytes = api.gitiles.fetch(
            host=parsed_url.hostname,
            project=project,
            path=props.version_history_path,
            ref=commit_hash,
        )
        history = api.json.loads(history_bytes.decode())
        supported_levels = get_supported_api_levels(history)

    with api.step.nest("get existing compat branches"):
        ls_remote_output = api.git(
            "ls-remote for existing branches",
            "ls-remote",
            "--heads",
            https_remote,
            stdout=api.raw_io.output_text(),
        ).stdout
        existing_compat_levels = get_existing_compat_levels(ls_remote_output)

    # In theory there could be multiple missing levels. In practice there won't
    # be because there's weeks between supporting each new level.
    missing_levels = supported_levels - existing_compat_levels

    if not missing_levels:
        summary = "Repository state is consistent with version_history.json."
        return RawResult(
            summary_markdown=summary,
            status=common_pb2.SUCCESS,
        )

    checkout = api.checkout.fuchsia_with_options(
        build_input=build_pb2.Build.Input(
            gitiles_commit=common_pb2.GitilesCommit(
                id=commit_hash,
                project=props.project,
                host=parsed_url.hostname,
            )
        ),
        project=props.project,
        manifest=props.manifest,
        remote=props.remote,
        # Skip for faster checkout.
        fetch_packages=False,
    )
    integration_root = checkout.project_path(props.project)

    with api.context(cwd=integration_root), api.step.nest("create compat branch"):
        created_branches = []
        refspecs = []
        for level in sorted(missing_levels):
            branch_name = f"compat/{level}"
            created_branches.append(branch_name)
            refspecs.append(f"{commit_hash}:refs/heads/{branch_name}")

        if refspecs:
            api.git.push(
                refs=refspecs,
                atomic=True,
                dryrun=props.dry_run,
            )
    if props.projects_to_initialize:
        # TODO(b/447826691): Refactor this logic into a shared module function
        # with create_branch.py and init_project_branch.py.
        with (
            api.step.nest("initialize project branches"),
            api.context(cwd=integration_root),
        ):
            for level in sorted(missing_levels):
                branch_name = f"compat/{level}"
                for project in props.projects_to_initialize:
                    with api.step.nest(project):
                        project_info_list = api.jiri.project(
                            projects=[project],
                            list_remote=True,
                        ).json.output
                        for project_info in project_info_list:
                            gerrit_host = api.jiri.read_manifest_element(
                                manifest=project_info["manifest"],
                                element_type="project",
                                element_name=project,
                            )["gerrithost"]
                            project_name = project_info["name"]
                            step_name = f"create branch {branch_name} in {project_name}"
                            if props.dry_run:
                                api.step.empty(f"(dry run) would {step_name}")
                            else:
                                api.gerrit.create_branch(
                                    name="create branch",
                                    host=gerrit_host,
                                    project=project,
                                    ref=branch_name,
                                    revision=project_info["revision"],
                                )

    summary = f"Successfully created branch: {', '.join(created_branches)}"
    if props.dry_run:
        summary = f"[DRY RUN] Would have created branch: {', '.join(created_branches)}"

    return RawResult(
        summary_markdown=summary,
        status=common_pb2.SUCCESS,
    )


def get_supported_api_levels(history: dict) -> set[int]:
    """Parses version history and returns a set of supported API levels."""
    api_levels = history.get("data", {}).get("api_levels", {})
    return {
        int(level)
        for level, data in api_levels.items()
        if data.get("phase") == "supported"
    }


def get_existing_compat_levels(ls_remote_output: str) -> set[int]:
    """Parses the output of `git ls-remote` to find compat branch levels."""
    pattern = re.compile(r"refs/heads/compat/(\d+)$")
    matches = (pattern.search(line) for line in ls_remote_output.strip().split("\n"))
    return {int(m.group(1)) for m in matches if m}


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    VERSION_HISTORY = {
        "data": {
            "api_levels": {
                "24": {"phase": "deprecated"},
                "25": {"phase": "supported"},
                "26": {"phase": "supported"},
                "27": {"phase": "in-development"},
            }
        }
    }

    def properties(
        dry_run: bool = False, projects_to_initialize: Sequence[str] | None = None
    ) -> recipe_test_api.TestData:
        return api.properties(
            InputProperties(
                remote="sso://fuchsia/integration",
                manifest="integration",
                dry_run=dry_run,
                projects_to_initialize=projects_to_initialize,
            )
        )

    def mock_ls_remote(
        api: TEST_DEPS, existing_levels: Iterable[int]
    ) -> recipe_test_api.TestData:
        """Helper to generate mock output for `git ls-remote`."""
        output = "\n".join(
            f"sha1-for-{lvl}\trefs/heads/compat/{lvl}" for lvl in existing_levels
        )
        return api.step_data(
            "get existing compat branches.ls-remote for existing branches",
            stdout=api.raw_io.output_text(output),
        )

    yield (
        api.test("success_one_missing")
        + properties()
        + api.gitiles.fetch(
            "get supported API level numbers.fetch",
            api.json.dumps(VERSION_HISTORY).encode(),
        )
        + mock_ls_remote(api, existing_levels=[25])
    )

    yield (
        api.test("success_multiple_missing")
        + properties()
        + api.gitiles.fetch(
            "get supported API level numbers.fetch",
            api.json.dumps(VERSION_HISTORY).encode(),
        )
        + mock_ls_remote(api, existing_levels=[])
    )

    yield (
        api.test("success_with_project_initialization")
        + properties(projects_to_initialize=["foo", "bar"])
        + api.gitiles.fetch(
            "get supported API level numbers.fetch",
            api.json.dumps(VERSION_HISTORY).encode(),
        )
        + mock_ls_remote(api, existing_levels=[25])
        + api.step_data(
            "initialize project branches.foo.jiri project",
            api.jiri.project(
                projects=[
                    {
                        "name": "foo",
                        "revision": "abcdef",
                        "manifest": "flower",
                    }
                ]
            ),
        )
        + api.step_data(
            "initialize project branches.foo.read manifest for foo",
            stdout=api.json.output(
                {"gerrithost": "https://fuchsia-review.googlesource.com"}
            ),
        )
        + api.step_data(
            "initialize project branches.bar.jiri project",
            api.jiri.project(
                projects=[
                    {
                        "name": "bar",
                        "revision": "123456",
                        "manifest": "rose",
                    }
                ]
            ),
        )
        + api.step_data(
            "initialize project branches.bar.read manifest for bar",
            stdout=api.json.output(
                {"gerrithost": "https://fuchsia-review.googlesource.com"}
            ),
        )
    )

    yield (
        api.test("success_dry_run")
        + properties(dry_run=True, projects_to_initialize=["foo"])
        + api.gitiles.fetch(
            "get supported API level numbers.fetch",
            api.json.dumps(VERSION_HISTORY).encode(),
        )
        + mock_ls_remote(api, existing_levels=[25])
        + api.step_data(
            "initialize project branches.foo.jiri project",
            api.jiri.project(
                projects=[
                    {
                        "name": "foo",
                        "revision": "abcdef",
                        "manifest": "flower",
                    }
                ]
            ),
        )
        + api.step_data(
            "initialize project branches.foo.read manifest for foo",
            stdout=api.json.output(
                {"gerrithost": "https://fuchsia-review.googlesource.com"}
            ),
        )
    )

    yield (
        api.test("success_not_dry_run")
        + properties(dry_run=False, projects_to_initialize=["foo"])
        + api.gitiles.fetch(
            "get supported API level numbers.fetch",
            api.json.dumps(VERSION_HISTORY).encode(),
        )
        + mock_ls_remote(api, existing_levels=[25])
        + api.step_data(
            "initialize project branches.foo.jiri project",
            api.jiri.project(
                projects=[
                    {
                        "name": "foo",
                        "revision": "abcdef",
                        "manifest": "flower",
                    }
                ]
            ),
        )
        + api.step_data(
            "initialize project branches.foo.read manifest for foo",
            stdout=api.json.output(
                {"gerrithost": "https://fuchsia-review.googlesource.com"}
            ),
        )
        + api.step_data(
            "initialize project branches.foo.create branch",
        )
    )

    yield (
        api.test("noop_fully_consistent")
        + properties()
        + api.gitiles.fetch(
            "get supported API level numbers.fetch",
            api.json.dumps(VERSION_HISTORY).encode(),
        )
        + mock_ls_remote(api, existing_levels=[25, 26])
    )

    yield (
        api.test("noop_no_supported_levels")
        + properties()
        + api.gitiles.fetch(
            "get supported API level numbers.fetch",
            api.json.dumps({"data": {"api_levels": {}}}).encode(),
        )
        + mock_ls_remote(api, existing_levels=[25, 26])
    )

    yield (
        api.test("success_cron_trigger")
        + properties()
        + api.step_data(
            "determine commit hash.get main branch HEAD",
            stdout=api.raw_io.output_text("abcdef123\trefs/heads/main"),
        )
        + api.gitiles.fetch(
            "get supported API level numbers.fetch",
            api.json.dumps(VERSION_HISTORY).encode(),
        )
        + mock_ls_remote(api, existing_levels=[25])
    )

    yield (
        api.test("success_ci_trigger")
        + api.buildbucket.ci_build()
        + properties()
        + api.gitiles.fetch(
            "get supported API level numbers.fetch",
            api.json.dumps(VERSION_HISTORY).encode(),
        )
        + mock_ls_remote(api, existing_levels=[25])
    )

    yield (
        api.test("failure_git_push", status="FAILURE")
        + properties()
        + api.gitiles.fetch(
            "get supported API level numbers.fetch",
            api.json.dumps(VERSION_HISTORY).encode(),
        )
        + mock_ls_remote(api, existing_levels=[])
        + api.step_data(
            "create compat branch.git push",
            retcode=1,
        )
    )
