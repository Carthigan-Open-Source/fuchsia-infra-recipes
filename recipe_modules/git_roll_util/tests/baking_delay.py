# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine import post_process

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/git_roll_util",
    "recipe_engine/json",
    "recipe_engine/step",
    "recipe_engine/time",
]


def RunSteps(api):
    res = api.git_roll_util.resolve_new_revision(
        "test_repo",
        "refs/heads/main",
        old_rev="old_hash",
        min_baking_delay_days=10,
    )
    api.step.empty("result").presentation.properties["new_rev"] = res


def GenTests(api):
    def test(name, *args, **kwargs):
        kwargs.setdefault("revision", "head_hash")
        return api.buildbucket_util.test(name, *args, **kwargs)

    # Note: 1700000000 is Tue Nov 14 22:13:20 2023 UTC.
    # 10 days before Nov 14 is Nov 4.
    commit_recent = {
        "id": "recent_hash",
        "committer": {"time": "Sun Nov 12 00:00:00 2023"},
    }
    commit_baked = {
        "id": "baked_hash",
        "committer": {"time": "Wed Nov 01 00:00:00 2023"},
    }

    yield (
        test("skips_recent_commit")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output([commit_recent, commit_baked]),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "baked_hash")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("nothing_ready")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output([commit_recent]),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "old_hash")
        + api.post_process(
            post_process.StepSuccess, "waiting for commits to bake in test_repo"
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("empty_log")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output([]),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "h3ll0")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("missing_time")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output([{"id": "no_time_hash"}, commit_baked]),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "baked_hash")
        + api.post_process(
            post_process.StepSuccess,
            "warning: skipped unparseable timestamps in test_repo",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("invalid_time")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output(
                [{"id": "invalid_time_hash", "committer": {"time": "not a date"}}]
            ),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "old_hash")
        + api.post_process(
            post_process.StepSuccess, "waiting for commits to bake in test_repo"
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("format_ctime_tz_negative_excludes")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output(
                [
                    {
                        "id": "tz_neg_too_young",
                        # Local time Nov 04 20:00 is >10 days before Nov 14 22:13,
                        # but with -0800 offset its UTC time is Nov 05 04:00 (<10 days),
                        # so timezone adjustment correctly excludes it!
                        "committer": {"time": "Sat Nov 04 20:00:00 2023 -0800"},
                    },
                    {
                        "id": "tz_neg_baked",
                        "committer": {"time": "Wed Nov 01 00:00:00 2023 -0800"},
                    },
                ]
            ),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "tz_neg_baked")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("format_ctime_tz_positive_includes")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output(
                [
                    {
                        "id": "tz_pos_included",
                        # Local time Nov 05 02:00 is <10 days before Nov 14 22:13,
                        # but with +0800 offset its UTC time is Nov 04 18:00 (>=10 days),
                        # so timezone adjustment correctly includes it!
                        "committer": {"time": "Sun Nov 05 02:00:00 2023 +0800"},
                    }
                ]
            ),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "tz_pos_included")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("format_iso_sql")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output(
                [
                    {
                        "id": "iso_hash",
                        "committer": {"time": "2023-11-01 00:00:00"},
                    }
                ]
            ),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "iso_hash")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("format_iso_with_tz")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output(
                [
                    {
                        "id": "iso_tz_hash",
                        "committer": {"time": "2023-11-01 00:00:00 +0000"},
                    }
                ]
            ),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "iso_tz_hash")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("format_iso_rfc3339")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output(
                [
                    {
                        "id": "iso_z_hash",
                        "committer": {"time": "2023-11-01T00:00:00Z"},
                    }
                ]
            ),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "iso_z_hash")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("unparseable_newest_with_young_and_baked")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output([{"id": "unparseable_hash"}, commit_recent, commit_baked]),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "baked_hash")
        + api.post_process(
            post_process.StepSuccess,
            "warning: skipped unparseable timestamps in test_repo",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        test("baked_newest_with_unparseable_ancestor")
        + api.time.seed(1700000000)
        + api.step_data(
            "log for baking check (test_repo)",
            api.json.output([commit_baked, {"id": "unparseable_old_hash"}]),
        )
        + api.post_process(post_process.PropertyEquals, "new_rev", "baked_hash")
        + api.post_process(
            post_process.DoesNotRun,
            "warning: skipped unparseable timestamps in test_repo",
        )
        + api.post_process(post_process.DropExpectation)
    )
