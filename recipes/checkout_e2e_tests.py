# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Integration tests for the `checkout` recipe module.

The `checkout` recipe module is very complicated and most of its edge cases are
not normally exercised in presubmit on recipe changes.

This recipe fills in those test coverage gaps by running the `checkout` module
with various build inputs to exercise the important edge cases.
"""

import difflib
from urllib.parse import urlparse

from recipe_engine import config_types
from recipe_engine import post_process
from recipe_engine.engine_types import StepPresentation

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2

DEPS = [
    "fuchsia/checkout",
    "fuchsia/git",
    "recipe_engine/context",
    "recipe_engine/defer",
    "recipe_engine/raw_io",
    "recipe_engine/step",
]

MANIFEST_REMOTE = "https://fuchsia.googlesource.com/infra/roller-tests/integration"
MANIFEST = "manifests/flower"
MANIFEST_PROJECT = "infra/roller-tests/integration"

CHECKOUT_KWARGS = {
    "remote": MANIFEST_REMOTE,
    "project": MANIFEST_PROJECT,
    "manifest": MANIFEST,
}


def RunSteps(api):
    def run_test(test_func):
        with api.step.nest(f"run {test_func.__name__}") as pres:
            test_func(api, pres)

    # Add test functions here.
    tests = [
        test_specific_commit,
    ]

    with api.defer.context() as defer:
        for test_func in tests:
            defer(run_test, test_func)


def test_specific_commit(api, pres):
    """Test triggering the checkout on a specific commit."""
    root = api.checkout.with_options(
        build_input=build_pb2.Build.Input(
            gitiles_commit=gitiles_commit(
                MANIFEST_REMOTE, "0c604e1ebd6deb1adc5f5d217bde6502888960fb"
            )
        ),
        **CHECKOUT_KWARGS,
    )
    check_log_change_ids(
        api,
        pres,
        root / MANIFEST_PROJECT,
        [
            "I83d9bb373163cff0025d18d2cadbe9cd8308dcc9",
            "Icabab94c38a49ae4b148297a726c9ac424af79b6",
        ],
    )


def gitiles_commit(remote: str, revision: str) -> common_pb2.GitilesCommit:
    url = urlparse(remote)
    return common_pb2.GitilesCommit(
        id=revision,
        project=url.path.lstrip("/"),
        host=url.hostname,
    )


def check_log_change_ids(
    api,
    pres: StepPresentation,
    directory: config_types.Path,
    want_change_ids: list[str],
):
    """Assert that a git log contains the correct change IDs.

    We use change IDs instead of git revisions because git revisions depend on
    the parent commit, so rebasing a commit changes its git revision, whereas
    change IDs are immutable representations of changes.
    """
    with api.context(cwd=directory):
        log_step = api.git.log(
            fmt="%(trailers:key=Change-Id,valueonly=true)",
            depth=len(want_change_ids),
            test_data="\n\n".join(want_change_ids),
            infra_step=True,
        )

    # The log includes a blank line between each commit that we need to
    # strip out.
    got_change_ids = [line for line in log_step.stdout.splitlines() if line]

    diff = list(difflib.unified_diff(want_change_ids, got_change_ids))
    if diff:
        log_step.presentation.status = api.step.FAILURE
        pres.step_text = "fail"
        pres.logs["diff (-want +got)"] = diff
        raise api.step.StepFailure("test case failed")
    else:
        pres.step_text = "pass"


def GenTests(api):
    yield (
        api.test("pass")
        # Expectation files aren't necessary because this is not a production
        # recipe.
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("fail", status="FAILURE")
        + api.step_data(
            "run test_specific_commit.git log",
            api.raw_io.stream_output_text("Iabc\nIdef\n"),
        )
        + api.post_process(post_process.DropExpectation)
    )
