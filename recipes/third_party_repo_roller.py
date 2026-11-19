# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for updating a third party repo to the greatest released version.

Searches the `import_from` repo for tags of the form "v${SEMANTIC_VERSION}",
where SEMANTIC_VERSION looks like ${MAJOR}.${MINOR}.${PATCH}. See
https://semver.org/.

Then updates the jiri manifest `import_in` in repo `project` with the revision
of the greatest semantic version.

Then updates the main branch of `import_from` to that same revision.

The dry_run property allows testing the auto-roller end-to-end. This is useful
because now we can have an auto-roller in staging, and we can block updates
behind 'dry_run' as a sort of feature gate. It is passed to
api.auto_roller.attempt_roll() which handles committing changes.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.third_party_repo_roller import InputProperties

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    baking_delay as baking_delay_module,
    checkout as checkout_module,
    gcloud as gcloud_module,
    git as git_module,
    gitiles as gitiles_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
    sso as sso_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    path as path_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    baking_delay: baking_delay_module.API
    checkout: checkout_module.API
    context: context_module.API
    git: git_module.API
    gitiles: gitiles_module.API
    jiri: jiri_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    sso: sso_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    gcloud: gcloud_module.TEST_API
    gitiles: gitiles_module.TEST_API
    jiri: jiri_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    time: time_module.TEST_API


PROPERTIES = InputProperties

COMMIT_MESSAGE = """[roll] Roll {header}
{body}
"""

COMMIT_HEADER = """{project} {old}..{new} ({count} commits)"""

# These footers must be set for the roll_comment recipe to be able to comment
# on the rolled CLs.
COMMENT_FOOTERS = """Rolled-Repo: {repo}
Rolled-Commits: {old}..{new}"""

# If we're embedding the original commit message, prepend 'Original-' to lines
# which begin with these tags.
ESCAPE_TAGS = [
    "Reviewed-on:",
    "Bug:",
    "Fixed:",
]
# If we're embedding the original commit message, remove lines which contain
# these tags.
FILTER_TAGS = [
    "Change-Id:",
    "Reviewed-by:",
    "Signed-off-by:",
    "Acked-by:",
    "CC:",
    "Tested-by:",
    "Commit-Queue:",
    "Testability-Review:",
    "API-Review:",
    "Auto-Submit:",
    "Fuchsia-Auto-Submit:",
]


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb2.RawResult | None:
    if props.owners:
        api.step.empty("owners", step_text=", ".join(props.owners))

    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
        project=props.project,
        # Ignore the build input; we should always check out the manifest
        # repository at HEAD before updating the manifest to reduce the
        # likelihood of merge conflicts.
        build_input=build_pb2.Build.Input(),
    )
    import_from_project = checkout.project(props.import_from)
    project_path = checkout.project_path(props.project)

    with (
        api.step.nest("edit manifest"),
        api.context(cwd=project_path, infra_steps=True),
    ):
        roll_from_repo = import_from_project["remote"]
        roll_from_repo = api.sso.sso_to_https(roll_from_repo)

        old_rev = import_from_project["revision"]
        new_rev = resolve_new_revision(
            api,
            roll_from_repo,
            props.min_baking_delay_days,
            old_rev,
            readonly=props.dry_run,
        )

        if not new_rev:
            api.step.empty(
                "nothing to roll",
                step_text=f"Waiting for tags to bake (min_baking_delay_days={props.min_baking_delay_days}).<br>"
                "To override for urgent CVEs: re-run builder with property min_baking_delay_days=0.",
            )
            return api.auto_roller.nothing_to_roll()
        if old_rev == new_rev:
            api.step.empty("nothing to roll", step_text="manifest up-to-date")
            return api.auto_roller.nothing_to_roll()

        log = api.gitiles.log(roll_from_repo, f"{old_rev}..{new_rev}", step_name="log")
        if not log:
            api.step.empty(
                "detected backwards roll",
                step_text=f"expected {old_rev[:7]} to precede {new_rev[:7]} in git history",
                status=api.step.INFRA_FAILURE,
            )

        api.jiri.edit_manifest(props.import_in, projects={props.import_from: new_rev})

    commit_message = write_commit_message(log, props.import_from, old_rev, new_rev)

    # Land the changes.
    change = api.auto_roller.attempt_roll(
        api.auto_roller.Options(
            remote=props.remote,
            dry_run=props.dry_run,
            roller_owners=props.owners,
        ),
        repo_dir=project_path,
        commit_message=commit_message,
        raise_on_failure=False,
    )

    roll_result = api.auto_roller.raw_result(change)

    # For clarity we update the main branch the same revision
    # that is pinned in the jiri manifest.
    import_from_dir = api.path.cast_to_path(import_from_project["path"])
    with api.context(cwd=import_from_dir):
        api.git.push(
            f"{new_rev}:main",
            step_name="fast forward main",
            dryrun=props.dry_run,
        )

    return roll_result


def write_commit_message(
    log: Sequence[Mapping[str, Any]],
    import_from: str,
    old_rev: str,
    new_rev: str,
) -> str:
    commit_lines = []
    for commit in log:
        commit_label = commit["id"][:7]
        commit_lines.append(f"{commit_label} {commit['message'].splitlines()[0]}")

    header = COMMIT_HEADER.format(
        project=import_from,
        old=old_rev[:7],
        new=new_rev[:7],
        count=len(log),
    )
    body = "\n" + "\n".join(commit_lines)

    return COMMIT_MESSAGE.format(header=header, body=body)


def resolve_new_revision(
    api: DEPS,
    repo: str,
    min_baking_delay_days: int,
    old_rev: str,
    readonly: bool | None = None,
) -> str | None:
    """Returns the latest baked revision, if all code needs to bake, returns None."""
    with api.step.nest("resolve new revision") as presentation:
        res = api.baking_delay.get_newest_baked_tag(
            repo_url=repo,
            min_baking_delay_days=min_baking_delay_days,
            old_rev=old_rev,
            tag_prefix="v",
            readonly=readonly,
        )
        assert res, "failed to resolve commit to roll (no tags found)"

        presentation.logs["greatest semantic version"] = res.latest_tag.name
        if not res.baked_tag:
            return None

        return res.baked_tag.commit_sha


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = dict(
            project="integration",
            manifest="minimal",
            remote="https://fuchsia.googlesource.com/integration",
            import_in="stem",
            import_from="fuchsia",
            owners=["nobody@google.com", "noreply@google.com"],
        )
        props.update(**kwargs)
        return api.properties(InputProperties(**props))

    def ls_remote(
        greatest_release_revision: str = "123abd",
    ) -> recipe_test_api.TestData:
        return api.step_data(
            "edit manifest.resolve new revision.ls-remote tags for fuchsia-fuchsia",
            api.raw_io.stream_output_text(
                "\n".join(
                    [
                        "a21bf2e6466095c7a2cdb991017da9639cf496e5\trefs/tags/v2.6.0",
                        f"{greatest_release_revision}\trefs/tags/v2.10.1",
                        "419c94b6e07f93610e5124a0be0a7ee7140006ed\trefs/tags/v2.6.1rc1",
                        "e8ae137c96444ea313485ed1118c5e43b2099cf1\tfoo/bar/baz",
                        "e8ae137c96444ea313485ed1118c5e43b2099cf2\trefs/tags/v1.2.3.4",
                    ]
                )
            ),
        )

    yield (
        api.test("successful")
        + properties()
        + ls_remote()
        + api.gitiles.log("edit manifest.log", "A", n=2, add_change_id=True)
        + api.auto_roller.success()
    )

    # If the repo is already at the greatest release, the recipe should not attempt
    # a roll.
    yield (
        api.test("noop")
        + properties()
        + ls_remote("123abc")
        + api.step_data(
            "jiri project",
            api.jiri.project(
                [
                    {
                        "remote": "https://fuchsia.googlesource.com/fuchsia",
                        "revision": "123abc",
                    },
                ]
            ),
        )
    )

    # If the currently pinned revision and the main revision are not equal,
    # but the gitiles log between them is empty, that probably means that the
    # currently pinned revision is actually *ahead* of main, according to
    # `gitiles log`. This sometimes happens, possibly due to GoB
    # synchronization issues, and we should fail instead of rolling backwards.
    yield (
        api.test("backwards_roll", status="INFRA_FAILURE")
        + properties()
        + ls_remote()
        + api.gitiles.log("edit manifest.log", "A", n=0)
    )

    # Baking delay tests
    base_time_epoch = 1787922000  # 2026-08-28T13:00:00Z
    seed_time = api.time.seed(base_time_epoch)

    yield (
        api.test("baking_delay_noop")
        + properties(min_baking_delay_days=10)
        + ls_remote("123abc")
        + seed_time
        + api.step_data(
            "jiri project",
            api.jiri.project(
                [
                    {
                        "remote": "https://fuchsia.googlesource.com/fuchsia",
                        "revision": "123abc",
                    },
                ]
            ),
        )
        + api.post_process(post_process.StepSuccess, "edit manifest.nothing to roll")
        + api.post_process(
            post_process.DoesNotRun,
            "edit manifest.resolve new revision.list sentinels for fuchsia-fuchsia/v",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("baking_delay_nothing_ready")
        + properties(min_baking_delay_days=10)
        + ls_remote("123abd")
        + seed_time
        + api.gcloud.storage_list(
            [],
            bucket="fuchsia-third-party-age",
            path="fuchsia-fuchsia/v/",
            step_name="edit manifest.resolve new revision.list sentinels for fuchsia-fuchsia/v",
        )
        + api.post_process(post_process.StepSuccess, "edit manifest.nothing to roll")
        + api.post_process(
            post_process.StepTextContains,
            "edit manifest.nothing to roll",
            ["Waiting for tags to bake"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("baking_delay_skips_recent_tag")
        + properties(min_baking_delay_days=10)
        + ls_remote("123abd")
        + seed_time
        + api.gcloud.storage_list(
            [
                # v2.6.0 (a21bf2e...) discovered 12 days ago (baked)
                {
                    "name": "gs://fuchsia-third-party-age/fuchsia-fuchsia/v/a21bf2e6466095c7a2cdb991017da9639cf496e5",
                    "create_time": "2026-08-16T13:00:00Z",
                },
                # v2.10.1 (123abd) is unseen
            ],
            bucket="fuchsia-third-party-age",
            path="fuchsia-fuchsia/v/",
            step_name="edit manifest.resolve new revision.list sentinels for fuchsia-fuchsia/v",
        )
        + api.gitiles.log(
            "edit manifest.log",
            "A",
            n=2,
            add_change_id=True,
        )
        + api.auto_roller.success()
        + api.post_process(
            post_process.StepCommandContains,
            "fast forward main",
            ["a21bf2e6466095c7a2cdb991017da9639cf496e5:main"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("baking_delay_success")
        + properties(min_baking_delay_days=10)
        + ls_remote("123abd")
        + seed_time
        + api.gcloud.storage_list(
            [
                # v2.10.1 (123abd) discovered 12 days ago (baked)
                {
                    "name": "gs://fuchsia-third-party-age/fuchsia-fuchsia/v/123abd",
                    "create_time": "2026-08-16T13:00:00Z",
                },
            ],
            bucket="fuchsia-third-party-age",
            path="fuchsia-fuchsia/v/",
            step_name="edit manifest.resolve new revision.list sentinels for fuchsia-fuchsia/v",
        )
        + api.gitiles.log(
            "edit manifest.log",
            "A",
            n=2,
            add_change_id=True,
        )
        + api.auto_roller.success()
        + api.post_process(
            post_process.StepCommandContains,
            "fast forward main",
            ["123abd:main"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("no_tags_found")
        + properties()
        + api.step_data(
            "edit manifest.resolve new revision.ls-remote tags for fuchsia-fuchsia",
            api.raw_io.stream_output_text(""),
        )
        + api.expect_exception("AssertionError")
        + api.post_process(post_process.DropExpectation)
    )
