# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from recipe_engine import post_process

from PB.recipes.fuchsia.roll_comment import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/gerrit",
    "fuchsia/git",
    "fuchsia/gitiles",
    "fuchsia/raw_result",
    "recipe_engine/buildbucket",
    "recipe_engine/defer",
    "recipe_engine/json",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties

# The value of this footer should be an https git repo URL.
ROLLED_REPO_FOOTER = "Rolled-Repo"

# This footer should have values of the form "<start_commit>..<end_commit>"
# (where <start_commit> is the old pinned revision, rather than the first
# rolled commit). For example, "9c21da0..5051fd4" includes all the commits
# after 9c21da0, up to and including 5051fd4.
ROLLED_COMMITS_FOOTER = "Rolled-Commits"

REVIEWED_ON_FOOTER = "Reviewed-on"
CHANGE_ID_FOOTER = "Change-Id"

# Copybara will add one of these footers to commits copied from Piper or
# another Gerrit host where the copy of the commit didn't go through Gerrit.
COPYBARA_FOOTERS = (
    "GitOrigin-RevId",
    "PiperOrigin-RevId",
)


@wrap_run_steps
def RunSteps(api, props):
    max_attempts = props.max_attempts or 3
    commit = api.buildbucket.build.input.gitiles_commit
    assert commit.host and commit.project and commit.id, (
        "recipe must be triggered by a gitiles commit"
    )

    dest_repo = f"https://{commit.host}/{commit.project}"
    dest_log = api.gitiles.log(
        dest_repo, commit.id, limit=1, step_name="get commit message"
    )
    commit_msg = dest_log[0]["message"]

    # Skip any Copybara commits. If a commit in repo "foo" is a Copybara'd from
    # a roller commit in repo "bar", then it's safe to assume that the commit in
    # repo "bar" already triggered a roll comment on the original CL, and
    # subsequent rolling via Copybara is of less interest.
    if from_copybara(api, commit_msg):
        api.step.empty("triggering commit is from copybara")
        return

    reviewed_on = api.git.read_commit_footer(commit_msg, REVIEWED_ON_FOOTER)
    roll_cl_url = None
    if reviewed_on:
        # Strip the repository name out of the CL URL, leaving only the hostname
        # and CL number, to avoid leaking internal repository names.
        url = urlparse(reviewed_on)
        cl_num = url.path.split("/")[-1]
        assert cl_num.isdigit(), (
            f"Reviewed-on footer doesn't end with an integer: {reviewed_on}"
        )
        roll_cl_url = f"https://{url.hostname}/{cl_num}"

    source_repos = api.git.read_commit_footer_multi(commit_msg, ROLLED_REPO_FOOTER)
    if not source_repos:
        api.step.empty(f'no "{ROLLED_REPO_FOOTER}" footer in commit message')
        return

    commit_ranges = api.git.read_commit_footer_multi(commit_msg, ROLLED_COMMITS_FOOTER)
    assert len(commit_ranges) == len(source_repos), (
        f"found differing counts of {ROLLED_REPO_FOOTER!r} and {ROLLED_COMMITS_FOOTER!r} footers"
    )

    # Defer results because comment failures shouldn't prevent the roller from
    # commenting on the rest of the changes.
    with api.defer.context() as defer:
        # Assume that if there are multiple Rolled-Repo and Rolled-Commits
        # footers, then they are intended to line up. I.e. the first Rolled-Repo
        # corresponds to the first Rolled-Commits footer, etc.
        for source_repo, commit_range in zip(source_repos, commit_ranges, strict=True):
            with api.step.nest(f"process {source_repo}"):
                source_log = api.gitiles.log(source_repo, commit_range, step_name="log")

                gerrit_host = api.gerrit.host_from_remote_url(source_repo)

                if props.gerrit_host_allowlist and gerrit_host not in map(
                    api.gerrit.normalize_host, props.gerrit_host_allowlist
                ):
                    api.step.empty(
                        "gerrit host not allow-listed", step_text=gerrit_host
                    )
                    continue

                for rolled_commit in source_log:
                    defer(
                        comment_on_commit,
                        api,
                        rolled_commit=rolled_commit,
                        source_repo=source_repo,
                        roll_cl_url=roll_cl_url,
                        gerrit_host=gerrit_host,
                        max_attempts=max_attempts,
                    )


def comment_on_commit(
    api,
    rolled_commit: dict[str, Any],
    source_repo: str,
    roll_cl_url: str,
    gerrit_host: str,
    max_attempts: int,
):
    revision = rolled_commit["id"]
    commit_msg = rolled_commit["message"]

    change_id = api.git.read_commit_footer(commit_msg, CHANGE_ID_FOOTER)
    reviewed_on = api.git.read_commit_footer(commit_msg, REVIEWED_ON_FOOTER)

    skip_reason = None
    if not change_id:
        # If no Change-Id is in the message then commenting will fail, so don't
        # bother trying to comment. We retrieve and pass the change number into
        # gerrit.set_review() because Change-Ids are sometimes copied when
        # cherry-picking and are less reliable than a change number at uniquely
        # identifying a CL.
        skip_reason = f"no {CHANGE_ID_FOOTER}"
    elif from_copybara(api, commit_msg):
        # Skip any commits made by Copybara that bypassed Gerrit.
        skip_reason = "copybara bypassed gerrit"
    elif not reviewed_on:
        # All Fuchsia-owned repos set the Reviewed-on footer for
        # commits that go through Gerrit. So if a commit doesn't set
        # the footer then either it came from a non-Fuchsia-owned repo
        # or it didn't go through Gerrit. In either case we shouldn't
        # try to add a comment.
        skip_reason = f"no {REVIEWED_ON_FOOTER} footer"
    elif urlparse(reviewed_on).netloc != gerrit_host:
        # If this is a Gerrit commit but it was reviewed on a different host,
        # skip it. This applies to repos that are mirrors of other
        # Gerrit-managed repos, such as Go.
        skip_reason = "reviewed on different gerrit host"
    else:
        m = re.search(r"/c/(.*)/[+]/", reviewed_on)
        if m:
            reviewed_on_project = m.group(1)
            rolled_repo_project = urlparse(source_repo).path.strip("/")
            if rolled_repo_project != reviewed_on_project:
                # This may happen if one project's git history is merged
                # into another's, and we shouldn't comment on all CLs in
                # the history of the merged project.
                skip_reason = "reviewed on different gerrit project"
        else:
            skip_reason = f"invalid {REVIEWED_ON_FOOTER} footer: {reviewed_on!r}"

    if skip_reason:
        step = api.step(f"skipping {revision}", None)
        step.presentation.step_text = skip_reason
        return

    change_number = urlparse(reviewed_on).path.split("/")[-1]
    assert change_number.isdigit(), (
        f"Invalid change number in {REVIEWED_ON_FOOTER} URL: {reviewed_on}"
    )

    message = "Change has been successfully rolled"
    if roll_cl_url:
        message += f": {roll_cl_url}"
    api.gerrit.set_review(
        f"comment on {revision}",
        change_number,
        host=gerrit_host,
        message=message,
        test_data=api.json.test_api.output({}),
        max_attempts=max_attempts,
    )


def from_copybara(api, commit_message):
    for footer in COPYBARA_FOOTERS:
        if api.git.read_commit_footer(commit_message, footer):
            return True
    return False


def GenTests(api):
    def properties(**kwargs):
        defaults = {
            "max_attempts": 3,
            "gerrit_host_allowlist": ["https://foo-review.googlesource.com"],
        }
        return api.properties(**{**defaults, **kwargs})

    remote = "https://foo.googlesource.com/bar-project"
    gerrit_project = "https://foo-review.googlesource.com/c/bar-project"

    yield (
        api.buildbucket_util.test("basic")
        + properties()
        + api.gitiles.log(
            "get commit message",
            "A",
            n=1,
            extra_footers={
                REVIEWED_ON_FOOTER: "https://foo-review.googlesource.com/c/foo-project/+/123456",
                ROLLED_REPO_FOOTER: remote,
                ROLLED_COMMITS_FOOTER: "1000005..100000a",
            },
        )
        + api.gitiles.log(
            f"process {remote}.log",
            "B",
            n=6,
            add_change_id=True,
            extra_footers={REVIEWED_ON_FOOTER: f"{gerrit_project}/+/12345"},
        )
    )

    yield (
        api.buildbucket_util.test("no_reviewed_on")
        + properties()
        + api.gitiles.log(
            "get commit message",
            "A",
            n=1,
            extra_footers={
                ROLLED_REPO_FOOTER: remote,
                ROLLED_COMMITS_FOOTER: "1000005..100000a",
            },
        )
        + api.gitiles.log(f"process {remote}.log", "B", n=1, add_change_id=True)
    )

    yield (
        api.buildbucket_util.test("triggering_commit_from_copybara")
        + properties()
        + api.gitiles.log(
            "get commit message",
            "A",
            n=1,
            extra_footers={
                ROLLED_REPO_FOOTER: remote,
                ROLLED_COMMITS_FOOTER: "1000005..100000a",
                COPYBARA_FOOTERS[0]: "blah",
            },
        )
    )

    yield (
        api.buildbucket_util.test("no_change_ids")
        + properties()
        + api.gitiles.log(
            "get commit message",
            "A",
            n=1,
            extra_footers={
                ROLLED_REPO_FOOTER: remote,
                ROLLED_COMMITS_FOOTER: "1000005..100000a",
            },
        )
        + api.gitiles.log(f"process {remote}.log", "B", n=1, add_change_id=False)
    )

    yield (
        api.buildbucket_util.test("wrong_reviewed_on")
        + properties()
        + api.gitiles.log(
            "get commit message",
            "A",
            n=1,
            extra_footers={
                ROLLED_REPO_FOOTER: remote,
                ROLLED_COMMITS_FOOTER: "1000005..100000a",
            },
        )
        + api.step_data(
            f"process {remote}.log",
            api.json.output(
                [
                    {
                        "id": "100000a",
                        "message": "\n".join(
                            [
                                f"{CHANGE_ID_FOOTER}: Iabc",
                                # Malformed Reviewed-on footer (missing "/c/"
                                # before project name).
                                f"{REVIEWED_ON_FOOTER}: https://foo-review.googlesource.com/foo/+/12345",
                            ]
                        ),
                    },
                    {
                        "id": "100000b",
                        "message": "\n".join(
                            [
                                f"{CHANGE_ID_FOOTER}: Ixyz",
                                # Project name matches `Rolled-Repo`, but Gerrit
                                # host does not.
                                f"{REVIEWED_ON_FOOTER}: https://wrong-review.googlesource.com/c/bar-project/+/456",
                            ]
                        ),
                    },
                    {
                        "id": "100000c",
                        "message": "\n".join(
                            [
                                f"{CHANGE_ID_FOOTER}: Ilmn",
                                # Gerrit host matches `Rolled-Repo`, but project
                                # name does not.
                                f"{REVIEWED_ON_FOOTER}: https://foo-review.googlesource.com/c/wrong-project/+/789",
                            ]
                        ),
                    },
                ]
            ),
        )
        + api.post_process(post_process.DoesNotRunRE, r"comment on")
    )

    yield (
        api.buildbucket_util.test("copybara")
        + properties()
        + api.gitiles.log(
            "get commit message",
            "A",
            n=1,
            extra_footers={
                ROLLED_REPO_FOOTER: remote,
                ROLLED_COMMITS_FOOTER: "1000005..100000a",
            },
        )
        + api.gitiles.log(
            f"process {remote}.log",
            "B",
            n=1,
            add_change_id=True,
            extra_footers={COPYBARA_FOOTERS[0]: 1234},
        )
        + api.post_process(post_process.DoesNotRunRE, r"comment on")
    )

    yield (
        api.buildbucket_util.test("multi_repo_roll_commit")
        + properties()
        + api.gitiles.log(
            "get commit message",
            "A",
            n=1,
            extra_footers=[
                (ROLLED_REPO_FOOTER, remote),
                (ROLLED_COMMITS_FOOTER, "1000005..100000a"),
                (ROLLED_REPO_FOOTER, "https://foo.googlesource.com/other"),
                (ROLLED_COMMITS_FOOTER, "abcdef..123456"),
            ],
        )
        + api.gitiles.log(
            f"process {remote}.log",
            "B",
            n=1,
            add_change_id=True,
        )
        + api.gitiles.log(
            "process https://foo.googlesource.com/other.log",
            "A",
            n=1,
            add_change_id=True,
        )
    )

    yield (
        api.buildbucket_util.test("no_footers")
        + properties()
        + api.gitiles.log("get commit message", "A", n=1)
    )

    # If we get a Gerrit error commenting on the first CL, we should still try
    # comment on the second one.
    yield (
        api.buildbucket_util.test("failed_comment", status="INFRA_FAILURE")
        + properties(max_attempts=1)
        + api.gitiles.log(
            "get commit message",
            "A",
            n=1,
            extra_footers={
                ROLLED_REPO_FOOTER: remote,
                ROLLED_COMMITS_FOOTER: "100000a..100000b",
            },
        )
        + api.step_data(
            f"process {remote}.log",
            api.json.output(
                [
                    {
                        "id": "100000a",
                        "message": "\n".join(
                            [
                                f"{CHANGE_ID_FOOTER}: Iabc",
                                f"{REVIEWED_ON_FOOTER}: {gerrit_project}/+/12345",
                            ]
                        ),
                    },
                    {
                        "id": "100000b",
                        "message": "\n".join(
                            [
                                f"{CHANGE_ID_FOOTER}: Ixyz",
                                f"{REVIEWED_ON_FOOTER}: {gerrit_project}/+/5678",
                            ]
                        ),
                    },
                ]
            ),
        )
        + api.step_data(f"process {remote}.comment on 100000a", retcode=1)
        + api.post_process(post_process.MustRun, f"process {remote}.comment on 100000b")
    )

    yield (
        api.buildbucket_util.test("host_not_allowlisted")
        + properties(gerrit_host_allowlist=["allowlisted-review.googlesource.com"])
        + api.gitiles.log(
            "get commit message",
            "A",
            n=1,
            extra_footers={
                ROLLED_REPO_FOOTER: remote,
                ROLLED_COMMITS_FOOTER: "100000a..100000b",
            },
        )
        + api.post_process(
            post_process.MustRun, f"process {remote}.gerrit host not allow-listed"
        )
        + api.post_process(post_process.DoesNotRunRE, r"comment on")
    )
