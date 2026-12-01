# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for rolling Fuchsia layers into upper layers."""

from __future__ import annotations

import collections
import datetime
import functools
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.fuchsia_roller import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    cipd_ensure as cipd_ensure_module,
    gcloud as gcloud_module,
    git as git_module,
    git_roll_util as git_roll_util_module,
    gitiles as gitiles_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
    roll_commit_message as roll_commit_message_module,
    sso as sso_module,
)
from RECIPE_MODULES.fuchsia.git import api as git_api
from RECIPE_MODULES.fuchsia.git_roll_util import api as git_roll_util_api
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    file as file_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    checkout: checkout_module.API
    cipd_ensure: cipd_ensure_module.API
    context: context_module.API
    file: file_module.API
    git: git_module.API
    git_roll_util: git_roll_util_module.API
    jiri: jiri_module.API
    json: json_module.API
    path: path_module.API
    raw_io: raw_io_module.API
    raw_result: raw_result_module.API
    roll_commit_message: roll_commit_message_module.API
    sso: sso_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    gcloud: gcloud_module.TEST_API
    git: git_module.TEST_API
    gitiles: gitiles_module.TEST_API
    jiri: jiri_module.TEST_API
    json: json_module.TEST_API
    path: path_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    time: time_module.TEST_API


PROPERTIES = InputProperties


# This recipe has two 'modes' of operation: production and dry-run. Which mode
# of execution should be used is dictated by the 'dry_run' property.
#
# The purpose of dry-run mode is to test the auto-roller end-to-end. This is
# useful because now we can have an auto-roller in staging, and we can block
# updates behind 'dry_run' as a sort of feature gate. It is passed to
# api.auto_roller.attempt_roll() which handles committing changes.
@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    with api.context(infra_steps=True):
        if props.roll_options.roller_owners:
            api.step.empty(
                "owners", step_text=", ".join(props.roll_options.roller_owners)
            )

    checkout = api.checkout.with_options(
        manifest=props.manifest,
        remote=props.remote,
        project=props.project,
        # Ignore the build input; we should always check out the manifest
        # repository at HEAD before updating the manifest to reduce the
        # likelihood of merge conflicts.
        build_input=build_pb2.Build.Input(),
        default_ref=props.remote_ref.removeprefix("refs/heads/")
        if props.remote_ref
        else "main",
        fetch_packages=False,
        partial=props.partial_checkout,
        # TODO(olivernewman): A long timeout is necessary because rollers into
        # fuchsia.git do an entire fuchsia checkout, and run on small machines.
        # Update the roller to use a smaller checkout.
        timeout=datetime.timedelta(minutes=45),
    )

    dest_project_info = checkout.project(props.manifest_project or props.project)
    project_path = api.path.cast_to_path(dest_project_info["path"])
    dest_revision = dest_project_info["revision"]

    repos_by_remote = {}
    paths_by_remote = {}

    repo_hashes = {}
    for repo in props.repos_to_roll:
        with api.context(cwd=project_path):
            # Read the remote URL of the repo we're rolling from.
            origin_manifest_element = api.jiri.read_manifest_element(
                manifest=repo.manifest,
                element_type=repo.element_type,
                element_name=repo.name,
            )

        roll_from_repo = origin_manifest_element.get("remote")
        if not roll_from_repo:
            raise api.step.StepFailure("manifest element missing 'remote' field")

        roll_from_repo = api.sso.sso_to_https(roll_from_repo)

        if repo.element_type == "project":
            paths_by_remote[roll_from_repo] = origin_manifest_element["path"]
        else:  # pragma: nocover
            assert not repo.update_submodule, (
                "update_submodule is only supported if element_type='project'"
            )

        repos_by_remote[roll_from_repo] = repo

        old_rev = origin_manifest_element["revision"]
        new_rev = api.git_roll_util.resolve_new_revision(
            roll_from_repo,
            props.default_ref,
            old_rev=old_rev,
            min_baking_delay_days=props.min_baking_delay_days,
            readonly=props.roll_options.dry_run,
        )
        assert new_rev, "failed to resolve commit to roll"

        repo_hashes[roll_from_repo] = (old_rev, new_rev)

    roll_resolver = api.cipd_ensure(
        api.resource("cipd.ensure"),
        "fuchsia/infra/multi-repo-roll-resolver/${platform}",
    )

    raw_dest_remote = props.roll_options.remote or dest_project_info["remote"]
    if "://" not in raw_dest_remote:
        raw_dest_remote = f"https://{raw_dest_remote}"
    dest_remote = (
        api.sso.sso_to_https(raw_dest_remote)
        .replace(".googlesource.com/a/", ".googlesource.com/")
        .rstrip("/")
        .removesuffix(".git")
    )
    dest_branch = (
        props.roll_options.upstream_ref or props.remote_ref or "main"
    ).removeprefix("refs/heads/")

    # multi-repo-roll-resolver outputs a list of "rolls", each of which contains
    # commits that must be rolled together. Each "roll" is a dictionary, and
    # each key-value pair is a remote URL and a list of commits (in the gitiles
    # log format) from that remote.
    resolve_step = api.step(
        "resolve rolls",
        [
            roll_resolver,
            "-branch",
            props.default_ref.removeprefix("refs/heads/"),
            "-dest-repo",
            f"{dest_remote},{dest_revision}",
            "-dest-branch",
            dest_branch,
            "-json-output",
            api.json.output(),
            "-error-output",
            api.raw_io.output_text(),
        ]
        + [
            f"{remote},{old_rev},{new_rev}"
            for remote, (old_rev, new_rev) in repo_hashes.items()
        ],
    )
    resolved: list[dict[str, list[dict]]] = resolve_step.json.output
    resolve_error: str = resolve_step.raw_io.output_text
    if resolve_error:
        resolve_step.presentation.status = api.step.WARNING
        resolve_step.presentation.step_summary_text = resolve_error

    if not resolved:
        api.step.empty("nothing to roll", step_text="manifests up-to-date")
        if resolve_error:
            raise api.step.StepFailure(resolve_error)
        return api.auto_roller.nothing_to_roll()

    commits_by_remote = collections.defaultdict(list)
    # Resolved output is in the order in which commits should be rolled, which
    # is the opposite of the normal reverse-chronological log order.
    for roll in reversed(resolved):
        for remote, commits in roll.items():
            commits_by_remote[remote].extend(list(reversed(commits)))

    # Convert from multi-repo-roll-resolver's output format to a list of lists
    # of `Roll` objects.
    grouped_rolls = []
    if props.roll_options.force_submit:
        # Generate a separate roll CL for codependent group of commits to make
        # blamelists more readable - most of the time there will only be one
        # commit in each group.
        for roll in resolved:
            grouped_rolls.append(
                [
                    api.git_roll_util.get_roll_from_log(
                        remote, repos_by_remote[remote].name, list(reversed(commits))
                    )
                    for remote, commits in roll.items()
                    if commits
                ]
            )
    else:
        # Squash all the commits into a single roll CL if not using
        # force-submit, since we don't want to have to run all the CLs through
        # presubmit separately.
        grouped_rolls.append(
            [
                api.git_roll_util.get_roll_from_log(
                    remote, repos_by_remote[remote].name, commits
                )
                for remote, commits in commits_by_remote.items()
            ]
        )

    with api.step.nest("roll output properties") as pres:
        for remote, (old_rev, new_rev) in repo_hashes.items():
            repo = repos_by_remote[remote]
            pres.properties[f"{repo.manifest}[{repo.name}]"] = (
                api.git_roll_util.output_property(
                    remote=remote,
                    repo_short_name=repo.name,
                    old_rev=old_rev,
                    new_rev=new_rev,
                )
            )

    # TODO(olivernewman): Squash some commits together if there are more than
    # ~25 to roll. This would limit the risk of Gerrit upload timeouts and other
    # failure modes that might result from trying to operate on too many CLs at
    # a time.

    def commit_edit(
        group: Sequence[git_roll_util_api.Roll],
    ) -> tuple[str, git_api.Author | None]:
        for roll in group:
            projects, imports = {}, {}
            repo = repos_by_remote[roll.repo_url]
            if repo.element_type == "project":
                projects[repo.name] = roll.new_revision
            elif repo.element_type == "import":
                imports[repo.name] = roll.new_revision
            else:  # pragma: nocover
                raise ValueError(f"invalid element_type {repo.element_type!r}")

            with (
                api.step.nest(f"roll {roll.new_revision}"),
                api.context(cwd=project_path),
            ):
                api.jiri.edit_manifest(
                    repo.manifest, projects=projects, imports=imports
                )
                if repo.element_type == "project":
                    project_rel_path = paths_by_remote[roll.repo_url]
                    repo_dir = project_path.joinpath(project_rel_path)
                    readme_path = repo_dir.parent.joinpath("README.fuchsia")
                    if api.path.exists(readme_path):
                        content = api.file.read_text("read README.fuchsia", readme_path)
                        url_exists = re.search(
                            r"^URL:\s*([^\s\n]+)",
                            content,
                            re.MULTILINE | re.IGNORECASE,
                        )
                        revision_exists = re.search(
                            r"^Revision:\s*([^\s\n]+)",
                            content,
                            re.MULTILINE | re.IGNORECASE,
                        )
                        if url_exists and revision_exists:
                            roll_revision = roll.new_revision
                            if roll.commits:
                                footer = api.git.read_commit_footer(
                                    roll.commits[0].message, "GitOrigin-RevId"
                                )
                                if footer:
                                    roll_revision = footer
                            with api.context(cwd=repo_dir):
                                fetch_step = api.git.fetch(
                                    url_exists.group(1),
                                    refspec=roll_revision,
                                    depth=1,
                                    filters="tree:0",
                                    recurse_submodules=False,
                                    ok_ret="any",
                                )
                            if fetch_step.retcode == 0:
                                # If the new roll's revision is a commit hash on
                                # the upstream, replace the README.fuchsia's
                                # Revision with this commit. This protects the
                                # Revision field from being updated to a commit
                                # hash that only exists on the forked repo.
                                new_content = re.sub(
                                    r"^(Revision:\s*)[^\s\n]+",
                                    r"\g<1>" + roll_revision,
                                    content,
                                    flags=re.MULTILINE | re.IGNORECASE,
                                )
                                if content != new_content:
                                    api.file.write_text(
                                        "update README.fuchsia",
                                        readme_path,
                                        new_content,
                                    )
                                    api.git.add(
                                        "stage README.fuchsia",
                                        pathspec=str(readme_path),
                                    )

                if repo.update_submodule:
                    update_submodule(
                        api,
                        roll.repo_url,
                        roll.new_revision,
                        path=paths_by_remote[roll.repo_url],
                    )

        author_override = api.git_roll_util.get_author_override(*group)
        # Redact the entire roll commit message if any repo in the group
        # requests redaction. If that becomes inconvenient for multi-repo
        # rollers, we can refactor this to redact only the individual repos.
        if any(repos_by_remote[roll.repo_url].redact_commit_messages for roll in group):
            commit_message = api.roll_commit_message.format_redacted(
                *group,
                send_comment=props.send_comment,
            )
        else:
            commit_message = api.roll_commit_message.format(
                *group,
                commit_divider=props.commit_divider,
                repos_using_commit_divider={
                    roll.short_name(): repos_by_remote[roll.repo_url].use_commit_divider
                    for roll in group
                },
                send_comment=props.send_comment,
            )
        return commit_message, author_override

    if props.remote_ref and not props.roll_options.upstream_ref:
        props.roll_options.upstream_ref = props.remote_ref
    change = api.auto_roller.attempt_roll(
        props.roll_options,
        repo_dir=project_path,
        edits=[functools.partial(commit_edit, group) for group in grouped_rolls],
        raise_on_failure=False,
    )

    res = api.auto_roller.raw_result(change)
    if resolve_error:
        raise api.step.StepFailure(f"{res.summary_markdown}\n\n{resolve_error}")
    return res


def update_submodule(api: DEPS, remote: str, new_revision: str, path: str) -> None:
    """Update the submodule corresponding to a Jiri project.

    This is a best effort at keeping submodules in fuchsia.git (which are used
    by Code Search) in sync with Jiri project state. Manual Jiri project rolls
    will still need the submodule-update builder to update the corresponding
    submodule asynchronously in a separate change.
    """
    matching_submodules = [
        name
        for name, info in api.git.list_submodules().items()
        if info["url"] == remote and info["path"] == path
    ]
    assert matching_submodules, (
        f"no matching submodule with path={path!r} and remote={remote!r}"
    )
    assert len(matching_submodules) == 1, matching_submodules
    api.git(
        "update submodule revision",
        "update-index",
        "--cacheinfo",
        f"160000,{new_revision},{path}",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    DEFAULT_NEW_REV = "fc4dc762688d2263b254208f444f5c0a4b91bc07"

    def properties(
        dry_run: bool = False,
        force_submit: bool = False,
        element_type: str = "project",
        commit_divider: str = "",
        **kwargs: Any,
    ) -> recipe_test_api.TestData:
        props = dict(
            project="integration",
            manifest="minimal",
            remote="https://fuchsia.googlesource.com/integration",
            default_ref="refs/heads/main",
            send_comment=True,
            roll_options=api.auto_roller.Options(
                remote="https://fuchsia.googlesource.com/integration",
                roller_owners=["nobody@google.com", "noreply@google.com"],
                dry_run=dry_run,
                force_submit=force_submit,
            ),
            commit_divider=commit_divider,
            partial_checkout=True,
            repos_to_roll=[
                {
                    "name": "fuchsia",
                    "manifest": "stem",
                    "element_type": element_type,
                    "use_commit_divider": commit_divider != "",
                }
            ],
        )
        props.update(**kwargs)
        return api.properties(InputProperties(**props))

    def test(name: str, **kwargs: Any) -> recipe_test_api.TestData:
        kwargs.setdefault("revision", DEFAULT_NEW_REV)
        return api.buildbucket_util.test(name, **kwargs)

    def read_manifest_element(
        output: Mapping[str, str], element_name: str = "fuchsia"
    ) -> recipe_test_api.TestData:
        return api.jiri.read_manifest_element(
            element_name=element_name,
            test_output=output,
        )

    def resolve_roll_data(
        data: Sequence[Mapping[str, Sequence[Mapping[str, Any]]]],
        error: str = "",
    ) -> recipe_test_api.TestData:
        chronological_data = [
            {remote: list(reversed(commits)) for remote, commits in roll.items()}
            for roll in data
        ]
        return api.step_data(
            "resolve rolls",
            api.json.output(chronological_data),
            api.raw_io.output_text(error),
        )

    # If available, we should always roll to the commit that triggered this build.
    yield (
        test("resolve_revision_from_bb_input")
        + properties()
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-integration", "README.fuchsia")
        )
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", add_change_id=True
                    )
                }
            ]
        )
        + api.step_data(
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.read README.fuchsia",
            api.file.read_text(
                "URL: https://fuchsia.googlesource.com/fuchsia\nRevision: 123abc"
            ),
        )
        + api.post_process(
            post_process.PropertyEquals,
            "stem[fuchsia]",
            {
                "name": "fuchsia",
                "old": "123abc",
                "new": DEFAULT_NEW_REV,
                "remote": "https://fuchsia.googlesource.com/fuchsia",
            },
        )
        + api.post_process(
            post_process.StepCommandContains,
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.update README.fuchsia",
            [
                "URL: https://fuchsia.googlesource.com/fuchsia\n"
                "Revision: 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c"
            ],
        )
        + api.auto_roller.success()
    )

    yield (
        test("resolve_revision_from_bb_input_copybara")
        + properties()
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-integration", "README.fuchsia")
        )
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A",
                        add_change_id=True,
                        extra_footers={"GitOrigin-RevId": "upstream456"},
                    )
                }
            ]
        )
        + api.step_data(
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.read README.fuchsia",
            api.file.read_text(
                "URL: https://fuchsia.googlesource.com/fuchsia\nRevision: 123abc"
            ),
        )
        + api.post_process(
            post_process.StepCommandContains,
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.git fetch",
            ["https://fuchsia.googlesource.com/fuchsia", "upstream456"],
        )
        + api.post_process(
            post_process.StepCommandContains,
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.update README.fuchsia",
            ["URL: https://fuchsia.googlesource.com/fuchsia\nRevision: upstream456"],
        )
        + api.post_process(post_process.DropExpectation)
        + api.auto_roller.success()
    )

    yield (
        test("resolve_revision_from_bb_input_readme_not_upstream")
        + properties()
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-integration", "README.fuchsia")
        )
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", add_change_id=True
                    )
                }
            ]
        )
        + api.step_data(
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.read README.fuchsia",
            api.file.read_text(
                "URL: https://fuchsia.googlesource.com/fuchsia\nRevision: 123abc"
            ),
        )
        + api.step_data(
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.git fetch",
            retcode=128,
        )
        + api.post_process(
            post_process.DoesNotRun,
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.update README.fuchsia",
        )
        + api.auto_roller.success()
    )

    yield (
        test("resolve_revision_from_bb_input_readme_non_git_url")
        + properties()
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-integration", "README.fuchsia")
        )
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", add_change_id=True
                    )
                }
            ]
        )
        + api.step_data(
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.read README.fuchsia",
            api.file.read_text("URL: https://example.com/archive\nRevision: 123abc"),
        )
        + api.step_data(
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.git fetch",
            retcode=128,
        )
        + api.post_process(
            post_process.DoesNotRun,
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.update README.fuchsia",
        )
        + api.auto_roller.success()
    )

    yield (
        test("resolve_revision_from_bb_input_readme_no_revision")
        + properties()
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-integration", "README.fuchsia")
        )
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", add_change_id=True
                    )
                }
            ]
        )
        + api.step_data(
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.read README.fuchsia",
            api.file.read_text(
                "Name: jitterentropy\n"
                "URL: https://fuchsia.googlesource.com/fuchsia\n"
                "Version: 3.7.0"
            ),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.git fetch",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.update README.fuchsia",
        )
        + api.auto_roller.success()
    )

    yield (
        test("resolve_revision_from_bb_input_readme_already_up_to_date")
        + properties()
        + api.path.exists(
            api.path.start_dir.joinpath("fuchsia-integration", "README.fuchsia")
        )
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", add_change_id=True
                    )
                }
            ]
        )
        + api.step_data(
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.read README.fuchsia",
            api.file.read_text(
                "URL: https://fuchsia.googlesource.com/fuchsia\n"
                "Revision: 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c"
            ),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.update README.fuchsia",
        )
        + api.auto_roller.success()
    )

    yield (
        test("resolve_revision_from_bb_input_no_readme_fuchsia")
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", add_change_id=True
                    )
                }
            ]
        )
        + api.post_process(
            post_process.DoesNotRun,
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.read README.fuchsia",
        )
        + api.auto_roller.success()
    )

    # If there is no buildbucket input, fall back to using gitiles to resolve
    # HEAD.
    yield (
        api.test("resolve_revision_from_gitiles")
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": "path",
            }
        )
        # We should fall back to using gitiles to resolve the revision.
        + api.git.get_remote_branch_head("git ls-remote", DEFAULT_NEW_REV)
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", add_change_id=True
                    )
                }
            ]
        )
        + api.auto_roller.success()
    )

    yield (
        test("resolve_error", status="FAILURE")
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", add_change_id=True
                    )
                }
            ],
            error="some error",
        )
        + api.auto_roller.success()
        + api.post_process(post_process.StepWarning, "resolve rolls")
        + api.post_process(post_process.SummaryMarkdownRE, "some error")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("resolve_error_nothing_to_roll", status="FAILURE")
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data([], error="some error")
        + api.post_process(post_process.StepWarning, "resolve rolls")
        + api.post_process(post_process.StepSuccess, "nothing to roll")
        + api.post_process(post_process.SummaryMarkdownRE, "some error")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("baking_delay_nothing_ready", repo="integration")
        + properties(min_baking_delay_days=10)
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": "path",
            }
        )
        + api.git.get_remote_branch_head("git ls-remote", DEFAULT_NEW_REV)
        + api.time.seed(1700000000)
        + api.step_data(
            "log for fuchsia-fuchsia/main",
            api.json.output([{"id": DEFAULT_NEW_REV, "parents": ["123abc"]}]),
        )
        + api.gcloud.storage_list(
            [],
            bucket="fuchsia-third-party-age",
            path="fuchsia-fuchsia/main/",
            step_name="list sentinels for fuchsia-fuchsia/main",
        )
        + resolve_roll_data([])
        + api.post_process(
            post_process.StepSuccess,
            "waiting for commits to bake in https://fuchsia.googlesource.com/fuchsia",
        )
        + api.post_process(post_process.StepSuccess, "nothing to roll")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("baking_delay_skips_recent_commit", repo="integration")
        + properties(min_baking_delay_days=10)
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": "path",
            }
        )
        + api.git.get_remote_branch_head("git ls-remote", DEFAULT_NEW_REV)
        + api.time.seed(1700000000)
        + api.step_data(
            "log for fuchsia-fuchsia/main",
            api.json.output(
                [
                    {"id": DEFAULT_NEW_REV, "parents": ["456def"]},
                    {"id": "456def", "parents": ["123abc"]},
                ]
            ),
        )
        + api.gcloud.storage_list(
            [
                # 456def discovered 12 days ago (baked)
                {
                    "name": "gs://fuchsia-third-party-age/fuchsia-fuchsia/main/456def",
                    "create_time": "2023-11-02T22:13:20Z",
                },
                # DEFAULT_NEW_REV is unseen
            ],
            bucket="fuchsia-third-party-age",
            path="fuchsia-fuchsia/main/",
            step_name="list sentinels for fuchsia-fuchsia/main",
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", n=1, add_change_id=True
                    )
                }
            ]
        )
        + api.auto_roller.success()
        + api.post_process(
            post_process.PropertyEquals,
            "stem[fuchsia]",
            {
                "name": "fuchsia",
                "old": "123abc",
                "new": "456def",
                "remote": "https://fuchsia.googlesource.com/fuchsia",
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("baking_delay_dry_run", repo="integration")
        + properties(min_baking_delay_days=10, dry_run=True)
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": "path",
            }
        )
        + api.git.get_remote_branch_head("git ls-remote", DEFAULT_NEW_REV)
        + api.time.seed(1700000000)
        + api.step_data(
            "log for fuchsia-fuchsia/main",
            api.json.output(
                [
                    {"id": DEFAULT_NEW_REV, "parents": ["456def"]},
                    {"id": "456def", "parents": ["123abc"]},
                ]
            ),
        )
        + api.gcloud.storage_list(
            [
                # 456def discovered 12 days ago (baked)
                {
                    "name": "gs://fuchsia-third-party-age/fuchsia-fuchsia/main/456def",
                    "create_time": "2023-11-02T22:13:20Z",
                },
                # DEFAULT_NEW_REV is unseen
            ],
            bucket="fuchsia-third-party-age",
            path="fuchsia-fuchsia/main/",
            step_name="list sentinels for fuchsia-fuchsia/main",
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", n=1, add_change_id=True
                    )
                }
            ]
        )
        + api.auto_roller.dry_run_success()
        + api.post_process(
            post_process.DoesNotRun,
            "upload sentinels for fuchsia-fuchsia/main",
        )
        + api.post_process(
            post_process.PropertyEquals,
            "stem[fuchsia]",
            {
                "name": "fuchsia",
                "old": "123abc",
                "new": "456def",
                "remote": "https://fuchsia.googlesource.com/fuchsia",
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("baking_delay_bypassed_by_input_commit")
        + properties(min_baking_delay_days=10)
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", add_change_id=True
                    )
                }
            ]
        )
        + api.auto_roller.success()
        + api.post_process(
            post_process.DoesNotRun,
            "log for fuchsia-fuchsia/main",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "list sentinels for fuchsia-fuchsia/main",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "upload sentinels for fuchsia-fuchsia/main",
        )
        + api.post_process(
            post_process.PropertyEquals,
            "stem[fuchsia]",
            {
                "name": "fuchsia",
                "old": "123abc",
                "new": DEFAULT_NEW_REV,
                "remote": "https://fuchsia.googlesource.com/fuchsia",
            },
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("baking_delay_multi_repo", repo="integration")
        + properties(
            min_baking_delay_days=10,
            repos_to_roll=[
                {"name": "foo", "manifest": "some/manifest", "element_type": "project"},
                {"name": "bar", "manifest": "some/manifest", "element_type": "project"},
            ],
            force_submit=True,
        )
        + read_manifest_element(
            {
                "remote": "https://foo.googlesource.com/foo",
                "revision": "old_foo",
                "path": "foo",
            },
            element_name="foo",
        )
        + read_manifest_element(
            {
                "remote": "https://foo.googlesource.com/bar",
                "revision": "old_bar",
                "path": "bar",
            },
            element_name="bar",
        )
        + api.git.get_remote_branch_head("git ls-remote", DEFAULT_NEW_REV)
        + api.git.get_remote_branch_head("git ls-remote (2)", DEFAULT_NEW_REV)
        + api.time.seed(1700000000)
        + api.step_data(
            "log for foo-foo/main",
            api.json.output(
                [
                    {"id": DEFAULT_NEW_REV, "parents": ["baked_foo"]},
                    {"id": "baked_foo", "parents": ["old_foo"]},
                ]
            ),
        )
        + api.gcloud.storage_list(
            [
                # baked_foo discovered 12 days ago (baked)
                {
                    "name": "gs://fuchsia-third-party-age/foo-foo/main/baked_foo",
                    "create_time": "2023-11-02T22:13:20Z",
                },
                # DEFAULT_NEW_REV is unseen
            ],
            bucket="fuchsia-third-party-age",
            path="foo-foo/main/",
            step_name="list sentinels for foo-foo/main",
        )
        + api.step_data(
            "log for foo-bar/main",
            api.json.output(
                [
                    {"id": DEFAULT_NEW_REV, "parents": ["baked_bar"]},
                    {"id": "baked_bar", "parents": ["old_bar"]},
                ]
            ),
        )
        + api.gcloud.storage_list(
            [
                # baked_bar discovered 12 days ago (baked)
                {
                    "name": "gs://fuchsia-third-party-age/foo-bar/main/baked_bar",
                    "create_time": "2023-11-02T22:13:20Z",
                },
                # DEFAULT_NEW_REV is unseen
            ],
            bucket="fuchsia-third-party-age",
            path="foo-bar/main/",
            step_name="list sentinels for foo-bar/main",
        )
        + resolve_roll_data(
            [
                {
                    "https://foo.googlesource.com/foo": api.gitiles.log_data(
                        "A", n=1, add_change_id=True
                    )
                },
                {
                    "https://foo.googlesource.com/bar": api.gitiles.log_data(
                        "B", n=1, add_change_id=True
                    )
                },
            ]
        )
        + api.post_process(post_process.StepSuccess, "resolve rolls")
        + api.post_process(
            post_process.StepCommandContains,
            "resolve rolls",
            [
                "https://foo.googlesource.com/foo,old_foo,baked_foo",
                "https://foo.googlesource.com/bar,old_bar,baked_bar",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test when the project to roll from is missing a 'remote' manifest attribute.
    yield (
        test("missing_manifest_project_remote", status="FAILURE")
        + properties()
        + read_manifest_element({"revision": "123abc"})
    )

    yield (
        test("successful_project_roll")
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": "path",
            }
        )
        + resolve_roll_data(
            [
                {"https://fuchsia.googlesource.com/fuchsia": [commit]}
                for commit in reversed(
                    api.gitiles.log_data("A", n=4, add_change_id=True)
                )
            ]
        )
        + api.auto_roller.success()
    )

    yield (
        test("roll_with_submodule")
        + properties(
            repos_to_roll=[
                {
                    "name": "fuchsia",
                    "manifest": "stem",
                    "element_type": "project",
                    "update_submodule": True,
                }
            ]
        )
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": "path",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", n=2, add_change_id=True
                    )
                }
            ]
        )
        # Cover the submodule-updating logic.
        + api.git.list_submodules(
            "roll 3e30158f2a7caccb7a9f6632a60011e7a44e1e5c.list submodules",
            "\n".join(
                [
                    "submodule.fuchsia.url=https://fuchsia.googlesource.com/fuchsia",
                    "submodule.fuchsia.path=path",
                ]
            ),
        )
        + api.auto_roller.success()
    )

    # Test a successful single-commit roll.
    yield (
        test("single_commit")
        + properties(commit_divider="BEGIN_FOOTER", remote_ref="refs/heads/not-main")
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "gerrithost": "https://origin-host-review.googlesource.com",
                "revision": "123abc",
                "path": "path",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A",
                        n=1,
                        add_change_id=True,
                        extra_footers={
                            "Reviewed-by": "reviewer@foo.com",
                            "Reviewed-on": "https://fuchsia-review.googlesource.com/fuchsia",
                            "Tested-by": "tester@foo.com",
                            "Signed-off-by": "signer@foo.com",
                            "CC": "watcher@foo.com",
                            "Commit-Queue": "committer@foo.com",
                            "Testability-Review": "reviewer@foo.com",
                            "API-Review": "reviewer@foo.com",
                            "Bug": "12345",
                            "Fixed": "12345",
                            # This line should be handled as if it's part of the quoted
                            # original commit message for a (double) revert/reland.
                            "> > Fixed": "456",
                        },
                    )
                }
            ]
        )
        + api.auto_roller.success()
    )

    # Test a successful single-commit roll with commit-message redaction enabled.
    yield (
        test("redact_commit_messages")
        + properties(
            repos_to_roll=[
                {
                    "name": "fuchsia",
                    "manifest": "stem",
                    "element_type": "project",
                    "redact_commit_messages": True,
                }
            ],
        )
        + read_manifest_element(
            {
                "remote": "sso://fuchsia/fuchsia",
                "revision": "123abc",
                "path": "path",
            },
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A",
                        n=1,
                        add_change_id=True,
                        extra_footers={
                            "Bug": "99999",
                            "Reviewed-on": "https://fuchsia-review.googlesource.com/c/fuchsia/+/54321",
                        },
                    )
                }
            ]
        )
        + api.auto_roller.success()
        + api.post_process(
            post_process.StepCommandContains,
            "git commit",
            [
                "-m",
                "[roll] Roll fuchsia 83a7614..3e30158 (1 commit)\n\n"
                "Rolled-Repo: https://fuchsia.googlesource.com/fuchsia\n"
                "Rolled-Commits: 83a7614b3b6095..3e30158f2a7cac\n"
                "Roller-URL: https://cr-buildbucket.appspot.com/build/8945511751514863184\n"
                "Roller-Owners: nobody@google.com, noreply@google.com\n"
                "CQ-Do-Not-Cancel-Tryjobs: true\n"
                "Change-Id: I28135185e8ac8c69d0b894c4be54ddbb0ea69d5c",
                "-a",
                "--no-verify",
                "--author",
                "Fake A <fake_A@fuchsia.infra.roller.fake_0.email.com>",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # The roller should not break if the committer email is invalid.
    yield (
        test("single_commit_invalid_email")
        + properties(commit_divider="BEGIN_FOOTER")
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "gerrithost": "https://origin-host-review.googlesource.com",
                "revision": "123abc",
                "path": "path",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A",
                        n=1,
                        # Email is invalid - contains multiple @ signs.
                        committer_email="invalid@invalid@invalid.com",
                        add_change_id=True,
                    )
                }
            ]
        )
        + api.auto_roller.success()
    )

    yield (
        test("multi_commit_roll")
        + properties(force_submit=True)
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": "path",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A",
                        n=1,
                        add_change_id=True,
                        extra_footers={
                            "Reviewed-by": "reviewer@foo.com",
                            "Reviewed-on": "https://fuchsia-review.googlesource.com/fuchsia",
                            "Tested-by": "tester@foo.com",
                            "Signed-off-by": "signer@foo.com",
                            "CC": "watcher@foo.com",
                            "Commit-Queue": "committer@foo.com",
                            "Testability-Review": "reviewer@foo.com",
                            "API-Review": "reviewer@foo.com",
                            "Bug": "12345",
                            "Fixed": "12345",
                            # This line should be handled as if it's part of the quoted
                            # original commit message for a (double) revert/reland.
                            "> > Fixed": "456",
                        },
                    )
                }
            ]
        )
    )

    # Test a successful roll of fuchsia into integration.
    yield (
        test("roll_from_non_https_remote")
        + properties()
        + read_manifest_element(
            {
                "remote": "sso://fuchsia/fuchsia",
                "gerrithost": "https://fuchsia-review.googlesource.com",
                "revision": "123abc",
                "path": "path",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", n=2, add_change_id=True
                    )
                }
            ]
        )
        + api.auto_roller.success()
    )

    # Test a no-op roll of fuchsia into integration (fuchsia is already pinned
    # to the target revision). The recipe should exit early without attempting
    # a roll.
    yield (
        test("fuchsia_noop", revision=DEFAULT_NEW_REV)
        + properties()
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": DEFAULT_NEW_REV,
                "path": "path",
            },
        )
        + resolve_roll_data([])
    )

    # Test a dry-run of the auto-roller for rolling fuchsia into integration. We
    # substitute in mock data for the first check that the CQ dry-run completed
    # by unsetting the CQ label to indicate that the CQ dry-run finished.
    yield (
        test("fuchsia_dry_run")
        + properties(dry_run=True, element_type="import")
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
            }
        )
        + resolve_roll_data(
            [
                {
                    "https://fuchsia.googlesource.com/fuchsia": api.gitiles.log_data(
                        "A", add_change_id=True
                    )
                }
            ]
        )
        + api.auto_roller.dry_run_success()
    )

    # Test for multi-repo handling where the triggering commit is in one of the
    # repositories rolled by the roller.
    yield (
        test(
            "multi_repo_triggering_commit", git_repo="https://foo.googlesource.com/bar"
        )
        + properties(
            repos_to_roll=[
                # This project should be skipped because it does not match the
                # triggering commit remote.
                {
                    "name": "foo",
                    "manifest": "some/manifest",
                    "element_type": "project",
                    "use_commit_divider": True,
                },
                {"name": "bar", "manifest": "some/manifest", "element_type": "project"},
            ],
            commit_divider="COMMIT_DIVIDER",
            force_submit=True,
        )
        + read_manifest_element(
            {
                "remote": "https://foo.googlesource.com/foo",
                "revision": "123abc",
                "path": "foo",
            },
            element_name="foo",
        )
        + read_manifest_element(
            {
                "remote": "https://foo.googlesource.com/bar",
                "revision": "a82345",
                "path": "bar",
            },
            element_name="bar",
        )
        + resolve_roll_data(
            [
                {
                    "https://foo.googlesource.com/foo": api.gitiles.log_data(
                        "A", n=1, add_change_id=True
                    )
                },
                {
                    "https://foo.googlesource.com/bar": api.gitiles.log_data(
                        "B", n=1, add_change_id=True
                    )
                },
            ]
        )
    )

    # Test for multi-repo handling where the triggering commit is *not* in one
    # of the repositories rolled by the roller.
    yield (
        test(
            "multi_repo_triggered_by_other_repo",
            git_repo="https://foo.googlesource.com/other",
        )
        + properties(
            repos_to_roll=[
                # This project should be skipped because it does not match the
                # triggering commit remote.
                {"name": "foo", "manifest": "some/manifest", "element_type": "project"},
                {"name": "bar", "manifest": "some/manifest", "element_type": "project"},
            ],
            force_submit=True,
        )
        + read_manifest_element(
            {
                "remote": "https://foo.googlesource.com/foo",
                "revision": "123abc",
                "path": "foo",
            },
            element_name="foo",
        )
        + read_manifest_element(
            {
                "remote": "https://foo.googlesource.com/bar",
                "revision": "a82345",
                "path": "bar",
            },
            element_name="bar",
        )
        + resolve_roll_data(
            [
                {
                    "https://foo.googlesource.com/foo": api.gitiles.log_data(
                        "A", n=1, add_change_id=True
                    )
                },
                {
                    "https://foo.googlesource.com/bar": api.gitiles.log_data(
                        "B", n=1, add_change_id=True
                    )
                },
            ]
        )
    )

    yield (
        test("dest_repo_normalization_and_upstream_ref")
        + properties(
            remote_ref="refs/heads/main",
            roll_options=api.auto_roller.Options(
                remote="fuchsia.googlesource.com/a/integration.git/",
                upstream_ref="refs/heads/releases/f20",
            ),
        )
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data([])
        + api.post_process(
            post_process.StepCommandContains,
            "resolve rolls",
            [
                "-dest-repo",
                "https://fuchsia.googlesource.com/integration,c22471f4e3f842ae18dd9adec82ed9eb78ed1127",
                "-dest-branch",
                "releases/f20",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("dest_repo_manifest_project_fallback")
        + properties(
            manifest_project="custom-manifest-repo",
            roll_options=api.auto_roller.Options(remote=""),
        )
        + read_manifest_element(
            {
                "remote": "https://fuchsia.googlesource.com/fuchsia",
                "revision": "123abc",
                "path": ".",
            }
        )
        + resolve_roll_data([])
        + api.post_process(
            post_process.StepCommandContains,
            "resolve rolls",
            [
                "-dest-repo",
                "https://fuchsia.googlesource.com/custom-manifest-repo,c22471f4e3f842ae18dd9adec82ed9eb78ed1127",
                "-dest-branch",
                "main",
            ],
        )
        + api.post_process(post_process.DropExpectation)
    )
