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

from recipe_engine import post_process

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.recipes.fuchsia.third_party_repo_roller import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/auto_roller",
    "fuchsia/baking_delay",
    "fuchsia/checkout",
    "fuchsia/gcloud",
    "fuchsia/git",
    "fuchsia/gitiles",
    "fuchsia/jiri",
    "fuchsia/raw_result",
    "fuchsia/sso",
    "recipe_engine/context",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
    "recipe_engine/step",
    "recipe_engine/time",
]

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
def RunSteps(api, props):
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
    log,
    import_from,
    old_rev,
    new_rev,
):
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


def resolve_new_revision(api, repo, min_baking_delay_days, old_rev, readonly=None):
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


def GenTests(api):
    def properties(**kwargs):
        props = dict(
            project="integration",
            manifest="minimal",
            remote="https://fuchsia.googlesource.com/integration",
            import_in="stem",
            import_from="fuchsia",
            owners=["nobody@google.com", "noreply@google.com"],
        )
        props.update(**kwargs)
        return api.properties(**props)

    def ls_remote(greatest_release_revision="123abd"):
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
