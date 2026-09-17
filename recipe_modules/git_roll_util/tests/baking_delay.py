# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import re
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gcloud as gcloud_module,
    git as git_module,
    git_roll_util as git_roll_util_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    properties as properties_module,
    step as step_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    gcloud: gcloud_module.API
    git: git_module.API
    git_roll_util: git_roll_util_module.API
    json: json_module.API
    properties: properties_module.API
    step: step_module.API
    time: time_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    gcloud: gcloud_module.TEST_API
    git: git_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    time: time_module.TEST_API


def RunSteps(api: DEPS):
    repo_url = api.properties.get(
        "repo_url", "https://fuchsia.googlesource.com/test_repo"
    )
    default_ref = api.properties.get("default_ref", "refs/heads/main")
    readonly = api.properties.get("readonly", None)
    res = api.git_roll_util.resolve_new_revision(
        repo_url,
        default_ref,
        old_rev="old_hash",
        min_baking_delay_days=10,
        readonly=readonly,
    )
    api.step.empty("result").presentation.properties["new_rev"] = res


def GenTests(api: TEST_DEPS):
    def build_with_bucket(bucket):
        return api.buildbucket.try_build(
            project="fuchsia",
            bucket=bucket,
            builder="my-builder",
        )

    base_time_epoch = 1787922000  # 2026-08-28T13:00:00Z
    seed_time = api.time.seed(base_time_epoch)

    commits_data = [
        {"id": "head_hash", "parents": ["baked_hash"]},
        {"id": "baked_hash", "parents": ["old_hash"]},
    ]

    # Test when a commit is baked
    yield (
        api.buildbucket_util.test("baked_commit")
        + build_with_bucket("global.ci")
        + seed_time
        + api.git.get_remote_branch_head("git ls-remote", "head_hash")
        + api.step_data(
            "log for fuchsia-test_repo/main",
            api.json.output(commits_data),
        )
        + api.gcloud.storage_list(
            [
                # baked_hash discovered 12 days ago (baked since delay is 10 days)
                {
                    "name": "gs://fuchsia-third-party-age/fuchsia-test_repo/main/baked_hash",
                    "create_time": "2026-08-16T13:00:00Z",
                },
            ],
            bucket="fuchsia-third-party-age",
            path="fuchsia-test_repo/main/",
            step_name="list sentinels for fuchsia-test_repo/main",
        )
        # head_hash is unseen, should be uploaded
        + api.post_process(
            post_process.StepCommandContains,
            "upload sentinels for fuchsia-test_repo/main",
            [re.compile("head_hash")],
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "baked_hash")
        + api.post_process(post_process.DropExpectation)
    )

    # Test when no commits are baked (nothing ready)
    yield (
        api.buildbucket_util.test("nothing_ready")
        + build_with_bucket("global.ci")
        + seed_time
        + api.git.get_remote_branch_head("git ls-remote", "head_hash")
        + api.step_data(
            "log for fuchsia-test_repo/main",
            api.json.output(commits_data),
        )
        + api.gcloud.storage_list(
            [
                # baked_hash discovered 5 days ago (cooking since delay is 10 days)
                {
                    "name": "gs://fuchsia-third-party-age/fuchsia-test_repo/main/baked_hash",
                    "create_time": "2026-08-23T13:00:00Z",
                },
            ],
            bucket="fuchsia-third-party-age",
            path="fuchsia-test_repo/main/",
            step_name="list sentinels for fuchsia-test_repo/main",
        )
        # head_hash is unseen, should be uploaded
        + api.post_process(
            post_process.StepCommandContains,
            "upload sentinels for fuchsia-test_repo/main",
            [re.compile("head_hash")],
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "old_hash")
        + api.post_process(
            post_process.StepSuccess,
            "waiting for commits to bake in https://fuchsia.googlesource.com/test_repo",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Test empty log from gitiles
    yield (
        api.buildbucket_util.test("empty_log")
        + seed_time
        + api.git.get_remote_branch_head("git ls-remote", "head_hash")
        + api.step_data(
            "log for fuchsia-test_repo/main",
            api.json.output([]),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "old_hash")
        + api.post_process(post_process.DropExpectation)
    )

    # Test try job (readonly) does not upload sentinels
    yield (
        api.buildbucket_util.test("try_job_readonly", tryjob=True)
        # Try job defaults to read-only
        + seed_time
        + api.git.get_remote_branch_head("git ls-remote", "head_hash")
        + api.step_data(
            "log for fuchsia-test_repo/main",
            api.json.output(commits_data),
        )
        + api.gcloud.storage_list(
            [],
            bucket="fuchsia-third-party-age",
            path="fuchsia-test_repo/main/",
            step_name="list sentinels for fuchsia-test_repo/main",
        )
        # Should NOT upload sentinels
        + api.post_process(
            post_process.DoesNotRun,
            "upload sentinels for fuchsia-test_repo/main",
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "old_hash")
        + api.post_process(post_process.DropExpectation)
    )

    # Test explicit readonly override
    yield (
        api.buildbucket_util.test("readonly_override")
        + build_with_bucket("global.ci")
        + api.properties(readonly=True)
        + seed_time
        + api.git.get_remote_branch_head("git ls-remote", "head_hash")
        + api.step_data(
            "log for fuchsia-test_repo/main",
            api.json.output(commits_data),
        )
        + api.gcloud.storage_list(
            [],
            bucket="fuchsia-third-party-age",
            path="fuchsia-test_repo/main/",
            step_name="list sentinels for fuchsia-test_repo/main",
        )
        # Should NOT upload sentinels
        + api.post_process(
            post_process.DoesNotRun,
            "upload sentinels for fuchsia-test_repo/main",
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "old_hash")
        + api.post_process(post_process.DropExpectation)
    )
