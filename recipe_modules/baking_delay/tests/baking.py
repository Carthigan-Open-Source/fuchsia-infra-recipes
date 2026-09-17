# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import re
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    baking_delay as baking_delay_module,
    gcloud as gcloud_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    properties as properties_module,
    raw_io as raw_io_module,
    step as step_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    baking_delay: baking_delay_module.API
    buildbucket: buildbucket_module.API
    gcloud: gcloud_module.API
    json: json_module.API
    properties: properties_module.API
    raw_io: raw_io_module.API
    step: step_module.API
    time: time_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    gcloud: gcloud_module.TEST_API
    json: json_module.TEST_API
    properties: properties_module.TEST_API
    raw_io: raw_io_module.TEST_API
    time: time_module.TEST_API


def RunSteps(api: DEPS):
    repo_url = api.properties.get("repo_url")
    min_baking_delay_days = api.properties.get("min_baking_delay_days", 1)
    readonly = api.properties.get("readonly", None)
    ref = api.properties.get("ref", None)
    old_rev = api.properties.get("old_rev", "C4")
    # Test get_newest_baked_commit
    if api.properties.get("test_get_newest", False):
        head_rev = api.properties.get("head_rev", "C1")

        newest = api.baking_delay.get_newest_baked_commit(
            repo_url,
            old_rev,
            head_rev,
            min_baking_delay_days,
            readonly,
            ref=ref,
        )
        api.step.empty("newest result", step_text=f"Newest SHA: {newest}")

    # Test get_newest_baked_tag
    if api.properties.get("test_tag", False):
        tag_prefix = api.properties.get("tag_prefix", "v")
        res = api.baking_delay.get_newest_baked_tag(
            repo_url, min_baking_delay_days, old_rev, tag_prefix, readonly
        )
        tag = res.baked_tag if res else None
        tag_name = tag.name if tag else None
        sha = tag.commit_sha if tag else None
        latest = res.latest_tag.name if res else None
        pres = api.step.empty(
            "tag result", step_text=f"Tag: {tag_name}, SHA: {sha}"
        ).presentation
        if latest:
            pres.properties["latest_tag"] = latest


def GenTests(api: TEST_DEPS):
    def build_with_bucket(bucket):
        return api.buildbucket.try_build(
            project="fuchsia",
            bucket=bucket,
            builder="my-builder",
        )

    base_time_epoch = 1787922000  # 2026-08-28T13:00:00Z
    seed_time = api.time.seed(base_time_epoch)

    # Zero-delay bypass test (returns head_rev immediately)
    yield (
        api.test("bypass_zero_delay")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_get_newest=True,
            old_rev="C4",
            head_rev="C1",
            min_baking_delay_days=0,
        )
        + api.post_process(
            post_process.StepTextEquals, "newest result", "Newest SHA: C1"
        )
        # Ensure no Gitiles or Git or GCS logs run
        + api.post_process(post_process.DoesNotRun, "log for github.com-stedolan-jq")
        + api.post_process(
            post_process.DoesNotRun, "list sentinels for github.com-stedolan-jq"
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Third-party Gitiles (remote) walking - C2 baked
    commits_data = [
        {"id": "C1", "parents": ["C2"]},
        {"id": "C2", "parents": ["C3"]},
        {"id": "C3", "parents": ["C4"]},
    ]

    yield (
        api.test("remote_walk_c2_baked")
        + build_with_bucket("global.ci")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_get_newest=True,
            old_rev="C4",
            head_rev="C1",
        )
        + api.step_data(
            "log for github.com-stedolan-jq",
            api.json.output(commits_data),
        )
        + api.gcloud.storage_list(
            [
                # C2 discovered 36 hours ago (baked)
                {
                    "name": "gs://fuchsia-third-party-age/github.com-stedolan-jq/C2",
                    "create_time": "2026-08-27T01:00:00Z",
                },
            ],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/",
            step_name="list sentinels for github.com-stedolan-jq",
        )
        # C1 is newer than C2 and unseen, should be uploaded
        + api.post_process(
            post_process.StepCommandContains,
            "upload sentinels for github.com-stedolan-jq",
            [re.compile("C1")],
        )
        # C3 is not checked because we stopped at C2 (baked)
        + api.post_process(
            post_process.StepCommandDoesNotContain,
            "upload sentinels for github.com-stedolan-jq",
            ["C3"],
        )
        + api.post_process(
            post_process.StepTextEquals, "newest result", "Newest SHA: C2"
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Third-party Gitiles (remote) walking - C3 baked, C2 cooking
    yield (
        api.test("remote_walk_c3_baked_c2_cooking")
        + build_with_bucket("global.ci")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_get_newest=True,
            old_rev="C4",
            head_rev="C1",
        )
        + api.step_data(
            "log for github.com-stedolan-jq",
            api.json.output(commits_data),
        )
        + api.gcloud.storage_list(
            [
                # C2 discovered 12 hours ago (cooking)
                {
                    "name": "gs://fuchsia-third-party-age/github.com-stedolan-jq/C2",
                    "create_time": "2026-08-28T01:00:00Z",
                },
                # C3 discovered 36 hours ago (baked)
                {
                    "name": "gs://fuchsia-third-party-age/github.com-stedolan-jq/C3",
                    "create_time": "2026-08-27T01:00:00Z",
                },
            ],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/",
            step_name="list sentinels for github.com-stedolan-jq",
        )
        # C1 is unseen, should be uploaded
        + api.post_process(
            post_process.StepCommandContains,
            "upload sentinels for github.com-stedolan-jq",
            [re.compile("C1")],
        )
        # C2 is in GCS, should NOT be uploaded
        + api.post_process(
            post_process.StepCommandDoesNotContain,
            "upload sentinels for github.com-stedolan-jq",
            ["C2"],
        )
        # C3 is baked, stops iteration. C4 is not checked.
        + api.post_process(
            post_process.StepTextEquals, "newest result", "Newest SHA: C3"
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Third-party Gitiles (remote) walking - Limit upload to 5
    many_commits = [{"id": f"C{i}", "parents": [f"C{i + 1}"]} for i in range(1, 10)]
    yield (
        api.test("remote_walk_limit_upload")
        + build_with_bucket("global.ci")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_get_newest=True,
            old_rev="C10",
            head_rev="C1",
        )
        + api.step_data(
            "log for github.com-stedolan-jq",
            api.json.output(many_commits),
        )
        + api.gcloud.storage_list(
            [],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/",
            step_name="list sentinels for github.com-stedolan-jq",
        )
        # Only C1..C5 should be uploaded
        + api.post_process(
            post_process.StepCommandContains,
            "upload sentinels for github.com-stedolan-jq",
            [
                re.compile("C1"),
                re.compile("C2"),
                re.compile("C3"),
                re.compile("C4"),
                re.compile("C5"),
            ],
        )
        + api.post_process(
            post_process.StepCommandDoesNotContain,
            "upload sentinels for github.com-stedolan-jq",
            ["C6", "C7", "C8", "C9"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # get_newest_baked_tag - Strict Semver filter and GCS check
    yield (
        api.test("get_tag_strict_semver")
        + build_with_bucket("global.ci")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_tag=True,
            min_baking_delay_days=1,
        )
        + api.step_data(
            "ls-remote tags for github.com-stedolan-jq",
            api.raw_io.stream_output_text(
                "SHA_v2\trefs/tags/v2.6.0\n"
                "SHA_v2_peeled\trefs/tags/v2.6.0^{}\n"
                "\n"  # Empty line (covers line 358)
                "MALFORMED_LINE\n"  # No tab (covers line 361)
                "SHA_main\trefs/heads/main\n"  # Not refs/tags/ (covers line 365)
                "SHA_rc\trefs/tags/v2.6.1rc1\n"  # Ignored (has rc)
                "SHA_four\trefs/tags/v1.2.3.4\n"  # Ignored (4 parts)
                "SHA_v3\trefs/tags/v2.10.1\n"  # Greatest semver tag
            ),
        )
        + api.gcloud.storage_list(
            [
                # v2.6.0 (peeled) is baked
                {
                    "name": "gs://fuchsia-third-party-age/github.com-stedolan-jq/v/SHA_v2_peeled",
                    "create_time": "2026-08-27T01:00:00Z",
                },
                # v2.10.1 is not in GCS (unseen)
            ],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/v/",
            step_name="list sentinels for github.com-stedolan-jq/v",
        )
        # Should upload sentinel for SHA_v3 (v2.10.1)
        + api.post_process(
            post_process.StepCommandContains,
            "upload sentinels for github.com-stedolan-jq/v",
            [re.compile("SHA_v3")],
        )
        # Should NOT upload for SHA_rc or SHA_four
        + api.post_process(
            post_process.StepCommandDoesNotContain,
            "upload sentinels for github.com-stedolan-jq/v",
            ["SHA_rc", "SHA_four"],
        )
        # Returns v2.6.0 because v2.10.1 is not baked
        + api.post_process(
            post_process.StepTextEquals,
            "tag result",
            "Tag: v2.6.0, SHA: SHA_v2_peeled",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # get_newest_baked_tag - No tags found
    yield (
        api.test("get_tag_no_tags")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_tag=True,
            min_baking_delay_days=1,
        )
        + api.step_data(
            "ls-remote tags for github.com-stedolan-jq",
            api.raw_io.stream_output_text(""),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "tag result",
            "Tag: None, SHA: None",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # get_newest_baked_tag - None baked
    yield (
        api.test("get_tag_none_baked")
        + build_with_bucket("global.ci")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_tag=True,
            min_baking_delay_days=1,
        )
        + api.step_data(
            "ls-remote tags for github.com-stedolan-jq",
            api.raw_io.stream_output_text("SHA_v1\trefs/tags/v1.0.0\n"),
        )
        + api.gcloud.storage_list(
            [],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/v/",
            step_name="list sentinels for github.com-stedolan-jq/v",
        )
        + api.post_process(
            post_process.StepTextEquals,
            "tag result",
            "Tag: None, SHA: None",
        )
        + api.post_process(
            post_process.PropertyEquals,
            "latest_tag",
            "v1.0.0",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # get_newest_baked_commit - remote walk empty log
    yield (
        api.test("remote_walk_empty_log")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_get_newest=True,
            old_rev="C4",
            head_rev="C1",
        )
        + api.step_data(
            "log for github.com-stedolan-jq",
            api.json.output([]),
        )
        + api.post_process(
            post_process.StepTextEquals, "newest result", "Newest SHA: None"
        )
        + api.post_process(post_process.DropExpectation)
    )

    # get_newest_baked_commit - remote walk gap
    gap_commits = [
        {"id": "C1", "parents": ["C2"]},
        # C2 is missing from log (gap)
    ]
    yield (
        api.test("remote_walk_gap")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_get_newest=True,
            old_rev="C4",
            head_rev="C1",
        )
        + api.step_data(
            "log for github.com-stedolan-jq",
            api.json.output(gap_commits),
        )
        + api.gcloud.storage_list(
            [],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/",
            step_name="list sentinels for github.com-stedolan-jq",
        )
        + api.post_process(
            post_process.StepTextEquals, "newest result", "Newest SHA: None"
        )
        + api.post_process(post_process.DropExpectation)
    )

    # get_newest_baked_commit - remote walk head not found
    yield (
        api.test("remote_walk_head_not_found")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_get_newest=True,
            old_rev="C4",
            head_rev="C1_MISSING",
        )
        + api.step_data(
            "log for github.com-stedolan-jq",
            api.json.output(commits_data),
        )
        + api.post_process(
            post_process.StepTextEquals, "newest result", "Newest SHA: None"
        )
        + api.post_process(post_process.DropExpectation)
    )

    # get_newest_baked_tag - zero delay bypass tag
    yield (
        api.test("get_tag_bypass_zero_delay")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_tag=True,
            min_baking_delay_days=0,
        )
        + api.step_data(
            "ls-remote tags for github.com-stedolan-jq",
            api.raw_io.stream_output_text(
                "SHA_v2\trefs/tags/v2.6.0\nSHA_v3\trefs/tags/v2.10.1\n"
            ),
        )
        # Returns greatest immediately without GCS checks
        + api.post_process(
            post_process.StepTextEquals,
            "tag result",
            "Tag: v2.10.1, SHA: SHA_v3",
        )
        + api.post_process(
            post_process.DoesNotRun, "list sentinels for github.com-stedolan-jq/v"
        )
        + api.post_process(post_process.DropExpectation)
    )

    # get_newest_baked_tag - all invalid
    yield (
        api.test("get_tag_all_invalid")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_tag=True,
            min_baking_delay_days=1,
        )
        + api.step_data(
            "ls-remote tags for github.com-stedolan-jq",
            api.raw_io.stream_output_text(
                "SHA_rc\trefs/tags/v2.6.1rc1\nSHA_four\trefs/tags/v1.2.3.4\n"
            ),
        )
        + api.post_process(
            post_process.StepTextEquals,
            "tag result",
            "Tag: None, SHA: None",
        )
        + api.post_process(post_process.DropExpectation)
    )

    # get_newest_baked_commit - zero diff (old_rev == head_rev)
    yield (
        api.test("remote_walk_zero_diff")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_get_newest=True,
            old_rev="C1",
            head_rev="C1",
        )
        + api.post_process(
            post_process.StepTextEquals, "newest result", "Newest SHA: C1"
        )
        + api.post_process(post_process.DoesNotRun, "log for github.com-stedolan-jq")
        + api.post_process(post_process.DropExpectation)
    )

    # get_newest_baked_commit - naive timestamp in GCS
    yield (
        api.test("remote_walk_naive_timestamp")
        + seed_time
        + api.properties(
            repo_url="https://github.com/stedolan/jq",
            test_get_newest=True,
            old_rev="C4",
            head_rev="C1",
        )
        + api.step_data(
            "log for github.com-stedolan-jq",
            api.json.output(commits_data),
        )
        + api.gcloud.storage_list(
            [
                # C2 discovered with naive timestamp (no tzinfo / Z suffix)
                {
                    "name": "gs://fuchsia-third-party-age/github.com-stedolan-jq/C2",
                    "create_time": "2026-08-27T01:00:00",
                },
            ],
            bucket="fuchsia-third-party-age",
            path="github.com-stedolan-jq/",
            step_name="list sentinels for github.com-stedolan-jq",
        )
        + api.post_process(
            post_process.StepTextEquals, "newest result", "Newest SHA: C2"
        )
        + api.post_process(post_process.DropExpectation)
    )
