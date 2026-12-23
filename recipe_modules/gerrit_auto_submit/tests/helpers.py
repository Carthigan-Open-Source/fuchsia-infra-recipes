# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Iterator
from dataclasses import dataclass

from google.protobuf import timestamp_pb2

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.cv.api.config.v2 import config as config_pb
from PB.go.chromium.org.luci.cv.api.v0 import run as run_pb, tryjob as tryjob_pb

from RECIPE_MODULES.fuchsia import (
    gerrit_auto_submit as gerrit_auto_submit_module,
    tree_status as tree_status_module,
)
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    luci_config as luci_config_module,
    raw_io as raw_io_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gerrit_auto_submit: gerrit_auto_submit_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    luci_config: luci_config_module.TEST_API
    raw_io: raw_io_module.TEST_API
    tree_status: tree_status_module.TEST_API


def RunSteps(api: DEPS) -> None:
    now = datetime.datetime(2026, 1, 1, 12, 0, 0)
    change = {
        "_number": 100,
        "project": "fuchsia",
        "branch": "refs/heads/main",
        "current_revision": "rev2",
        "current_revision_number": 2,
        "revisions": {
            "rev1": {
                "_number": 1,
                "kind": "REWORK",
                "commit": {"message": "Title\n\nChange-Id: I1\n"},
            },
            "rev2": {
                "_number": 2,
                "kind": "NO_CHANGE",
                "commit": {"message": "Title\n\nChange-Id: I1\n"},
            },
        },
    }

    # `cache_unmatched=False` retries failed/unmatched lookups instead of
    # remembering them for the rest of the build.
    assert (
        api.gerrit_auto_submit.cq_config_for_change(
            "fuchsia-review.googlesource.com",
            change,
            project="turquoise",
            cache_unmatched=False,
        )
        is None
    )
    cq_info = api.gerrit_auto_submit.cq_config_for_change(
        "fuchsia-review.googlesource.com",
        change,
        project="turquoise",
        cache_unmatched=False,
    )
    assert cq_info is not None
    assert cq_info.tree_name == "fuchsia"
    assert cq_info.disable_reuse_footers == frozenset({"Depends-On"})

    tree_cache: gerrit_auto_submit_module.api.TreeStatusCache = {}
    status = api.gerrit_auto_submit.get_tree_status(cq_info.tree_name, tree_cache)
    assert status is not None and status.open

    assert api.gerrit_auto_submit.is_presubmit_verified_reusable(
        change, 1, disable_reuse_footers=cq_info.disable_reuse_footers
    )

    run = run_pb.Run(
        mode="DRY_RUN",
        status=run_pb.Run.SUCCEEDED,
        tryjob_invocations=[
            tryjob_pb.TryjobInvocation(
                critical=True,
                builder_config=config_pb.Verifiers.Tryjob.Builder(disable_reuse=True),
                attempts=[
                    tryjob_pb.TryjobInvocation.Attempt(
                        result=tryjob_pb.TryjobResult(
                            buildbucket=tryjob_pb.TryjobResult.Buildbucket(id=12345)
                        )
                    )
                ],
            )
        ],
    )
    run.cls.append(run_pb.GerritChange(patchset=1))
    reason, _ = api.gerrit_auto_submit.unusable_tryjobs_reason(
        now,
        change,
        [run],
        disable_reuse_footers=cq_info.disable_reuse_footers,
        require_reuse=True,
    )
    assert reason == "passing CV run has tryjobs CV never reuses"

    reason, tryjob_age = api.gerrit_auto_submit.unusable_tryjobs_reason(
        now,
        change,
        [run],
        disable_reuse_footers=cq_info.disable_reuse_footers,
        require_reuse=False,
    )
    assert reason is None
    assert tryjob_age == datetime.timedelta(hours=1)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    fresh_create_time = timestamp_pb2.Timestamp()
    fresh_create_time.FromDatetime(datetime.datetime(2026, 1, 1, 11, 0, 0))
    yield (
        api.test("public_helpers")
        + api.step_data(
            "match-config",
            api.raw_io.stream_output_text(""),
        )
        + api.step_data(
            "match-config (2)",
            api.raw_io.stream_output_text("  Matched: main\n"),
        )
        + api.luci_config.mock_config(
            project="turquoise",
            config_name="commit-queue.cfg",
            data=(
                'config_groups {\n  name: "main"\n'
                '  verifiers {\n    tree_status { tree_name: "fuchsia" }\n'
                '    tryjob { builders { disable_reuse_footers: "Depends-On" } }\n'
                "  }\n}\n"
            ),
        )
        + api.tree_status.get(state="OPEN", tree_name="fuchsia")
        + api.buildbucket.simulated_get_multi(
            [build_pb2.Build(id=12345, create_time=fresh_create_time)],
            step_name="get tryjobs for 100",
        )
        + api.post_process(post_process.DropExpectation)
    )
