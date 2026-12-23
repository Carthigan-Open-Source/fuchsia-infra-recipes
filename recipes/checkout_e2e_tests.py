# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Integration tests for the `checkout` recipe module.

The `checkout` recipe module is very complicated and most of its edge cases are
not normally exercised in presubmit on recipe changes.

This recipe fills in those test coverage gaps by running the `checkout` module
with various build inputs to exercise the important edge cases.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from urllib.parse import urlparse

from recipe_engine import config_types, post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_engine import result as result_pb2

from RECIPE_MODULES.fuchsia import (
    checkout as checkout_module,
    git as git_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    context as context_module,
    defer as defer_module,
    path as path_module,
    raw_io as raw_io_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    checkout: checkout_module.API
    context: context_module.API
    defer: defer_module.API
    git: git_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    raw_io: raw_io_module.TEST_API


MANIFEST_REMOTE = "https://fuchsia.googlesource.com/infra/checkout-tests/integration"
MANIFEST = "manifest"
MANIFEST_PROJECT = "infra/checkout-tests/integration"

CHECKOUT_KWARGS = {
    "remote": MANIFEST_REMOTE,
    "project": MANIFEST_PROJECT,
    "manifest": MANIFEST,
}


@wrap_run_steps
def RunSteps(api: DEPS) -> result_pb2.RawResult | None:
    def run_test(test_func: Callable[[DEPS], None]) -> None:
        test_case_name = test_func.__name__
        with api.step.nest(f"run {test_case_name}") as pres:
            try:
                test_func(api)
            except api.step.StepFailure as exc:
                exc.reason = f"Test case {test_case_name} failed: " + exc.reason
                pres.step_text = "fail"
                raise
            else:
                pres.step_text = "pass"

    # Add test functions here.
    tests = [
        test_specific_commit,
        test_unsubmitted_change,
        test_unsubmitted_change_in_unrolled_repo,
        test_stacked_change,
        test_depends_on_change_in_other_repo,
        test_reuse_checkout,
    ]

    with api.defer.context() as defer:
        for test_func in tests:
            defer(run_test, test_func)

    return result_pb2.RawResult(
        summary_markdown="All test cases passed!",
        status=common_pb2.SUCCESS,
    )


############################    BEGIN TEST CASES    ############################


def test_specific_commit(api: DEPS) -> None:
    """Test triggering the checkout on a specific commit."""
    checkout = api.checkout.with_options(
        build_input=build_pb2.Build.Input(
            gitiles_commit=gitiles_commit(
                MANIFEST_REMOTE, "814cdd8a5162ed19467eaf34d0d13efd05f0a0a9"
            )
        ),
        path=api.path.mkdtemp(),
        **CHECKOUT_KWARGS,
    )
    check_log_change_ids(
        api,
        checkout.root_dir / "integration",
        [
            "Ic699cd32566656d40b87d74b6fd41ed621341d8c",
        ],
    )


def test_unsubmitted_change(api: DEPS) -> None:
    """Test checkouts in a build triggered by an unsubmitted Gerrit CL."""
    checkout = api.checkout.with_options(
        build_input=build_pb2.Build.Input(
            gerrit_changes=parse_gerrit_change(
                # We use specifically patchset 1 of this change. Patchset 1 does
                # not have a parent CL but the latest patchset does. The
                # checkout logic should use the triggering patchset (i.e.
                # patchset #1) and so the checkout should not include the parent
                # CL.
                "https://fuchsia-review.googlesource.com/c/infra/checkout-tests/project1/+/1299604/1"
            ),
            gitiles_commit=gitiles_commit(
                MANIFEST_REMOTE, "814cdd8a5162ed19467eaf34d0d13efd05f0a0a9"
            ),
        ),
        path=api.path.mkdtemp(),
        **CHECKOUT_KWARGS,
    )
    check_log_change_ids(
        api,
        checkout.root_dir / "project1",
        [
            # ID of the unsubmitted change.
            "I4a64fbdadbaadb38a2c4b51e6cf10cd22b0c90e2",
            # ID of the currently pinned change.
            "If3edbc5f7bf65cf26d8677c32e63aecb483a75dc",
        ],
    )


def test_unsubmitted_change_in_unrolled_repo(api: DEPS) -> None:
    """Test checkouts in a build triggered by an unsubmitted Gerrit CL.

    The CL is in a repository whose pinned version in the integration repo is
    one commit behind the tip of the `main` branch.
    """
    checkout = api.checkout.with_options(
        build_input=build_pb2.Build.Input(
            gerrit_changes=parse_gerrit_change(
                "https://fuchsia-review.googlesource.com/c/infra/checkout-tests/project2/+/1299848/1"
            ),
            gitiles_commit=gitiles_commit(
                MANIFEST_REMOTE, "814cdd8a5162ed19467eaf34d0d13efd05f0a0a9"
            ),
        ),
        path=api.path.mkdtemp(),
        **CHECKOUT_KWARGS,
    )
    check_log_change_ids(
        api,
        checkout.root_dir / "project2",
        [
            # ID of the unsubmitted change.
            "Ic8237107e2df0eb83e7f0a1097d5db5cd3b7b080",
            # ID of the currently pinned change.
            "I20cfee5b3ec428173db74ff22d402b0408bd3955",
        ],
    )


def test_stacked_change(api: DEPS) -> None:
    """Test checkouts in a build triggered by an unsubmitted Gerrit CL with an
    unsubmitted parent CL.
    """
    checkout = api.checkout.with_options(
        build_input=build_pb2.Build.Input(
            gerrit_changes=parse_gerrit_change(
                # This change is at the top of a 2-CL stack. Both CLs should be
                # patched into the checkout.
                "https://fuchsia-review.googlesource.com/c/infra/checkout-tests/project1/+/1299847/2"
            ),
        ),
        path=api.path.mkdtemp(),
        **CHECKOUT_KWARGS,
    )
    check_log_change_ids(
        api,
        checkout.root_dir / "project1",
        [
            # ID of the triggering change.
            "I4ed2d80ff48881700202a496f2388771b53c9c8f",
            # ID of the previous CL in the stack.
            "I2180d00f57ef60108258882274814e0d90f4d265",
        ],
    )


def test_depends_on_change_in_other_repo(api: DEPS) -> None:
    """Test checkouts in a build triggered by an unsubmitted Gerrit CL with a
    "Depends-on" footer.
    """
    checkout = api.checkout.with_options(
        build_input=build_pb2.Build.Input(
            gerrit_changes=parse_gerrit_change(
                # This change has a "Depends-on" footer in its commit message
                # that references a change in project2.
                "https://fuchsia-review.googlesource.com/c/infra/checkout-tests/project1/+/1299849/1"
            ),
        ),
        path=api.path.mkdtemp(),
        **CHECKOUT_KWARGS,
    )
    check_log_change_ids(
        api,
        checkout.root_dir / "project1",
        [
            # ID of the triggering change.
            "I6d2d85c64e33a1d09ae94efa43e530c4a48d0faf",
        ],
    )
    check_log_change_ids(
        api,
        checkout.root_dir / "project2",
        [
            # ID of the triggering change's dependency.
            "Ic8237107e2df0eb83e7f0a1097d5db5cd3b7b080",
        ],
    )


def test_reuse_checkout(api: DEPS) -> None:
    """Test doing a second checkout operation in the same directory.

    Setting `use_incremental_cache=True` should ensure that any patches from the
    previous checkout are cleaned up.
    """
    commit = gitiles_commit(MANIFEST_REMOTE, "814cdd8a5162ed19467eaf34d0d13efd05f0a0a9")
    checkout_dir = api.path.mkdtemp()
    api.checkout.with_options(
        build_input=build_pb2.Build.Input(
            gerrit_changes=parse_gerrit_change(
                "https://fuchsia-review.googlesource.com/c/infra/checkout-tests/project1/+/1299604/1"
            ),
            gitiles_commit=commit,
        ),
        path=checkout_dir,
        use_incremental_cache=True,
        **CHECKOUT_KWARGS,
    )
    check_log_change_ids(
        api,
        checkout_dir / "project1",
        [
            # ID of the unsubmitted change.
            "I4a64fbdadbaadb38a2c4b51e6cf10cd22b0c90e2",
            # ID of the currently pinned change.
            "If3edbc5f7bf65cf26d8677c32e63aecb483a75dc",
        ],
    )

    api.checkout.with_options(
        build_input=build_pb2.Build.Input(
            gerrit_changes=parse_gerrit_change(
                "https://fuchsia-review.googlesource.com/c/infra/checkout-tests/project2/+/1299848/1"
            ),
            gitiles_commit=commit,
        ),
        path=checkout_dir,
        use_incremental_cache=True,
        **CHECKOUT_KWARGS,
    )
    # After the second checkout using a Gerrit change in a different project,
    # the project containing the Gerrit change that was used for the first
    # checkout should be reset.
    check_log_change_ids(
        api,
        checkout_dir / "project1",
        [
            # ID of the currently pinned change.
            "If3edbc5f7bf65cf26d8677c32e63aecb483a75dc",
        ],
    )


#############################    END TEST CASES    #############################


def gitiles_commit(remote: str, revision: str) -> common_pb2.GitilesCommit:
    url = urlparse(remote)
    return common_pb2.GitilesCommit(
        id=revision,
        project=url.path.lstrip("/"),
        host=url.hostname,
    )


def parse_gerrit_change(url: str) -> list[common_pb2.GerritChange]:
    parsed = urlparse(url)
    # Prevent copy-pastes of *.git.corp.google.com URLs.
    assert parsed.hostname and parsed.hostname.endswith(".googlesource.com"), (
        f"malformed hostname {parsed.hostname!r}"
    )
    match = re.match(
        r"^/c/(?P<project>[\w\-_/]+)/\+/(?P<change>\d+)/(?P<patchset>\d+)$",
        parsed.path,
    )
    assert match, "invalid change URL"
    return [
        common_pb2.GerritChange(
            host=parsed.hostname,
            project=match.group("project"),
            change=int(match.group("change")),
            patchset=int(match.group("patchset")),
        )
    ]


def check_log_change_ids(
    api: DEPS,
    directory: config_types.Path,
    want_change_ids: list[str],
) -> None:
    """Assert that a git log contains the correct change IDs.

    We use change IDs instead of git revisions because git revisions depend on
    the parent commit, so rebasing a commit changes its git revision, whereas
    change IDs are immutable representations of changes.
    """
    with api.context(cwd=directory):
        log_step = api.git.log(
            fmt="%(trailers:key=Change-Id,valueonly=true)",
            depth=max(10, len(want_change_ids)),
            test_data="\n\n".join(want_change_ids),
            infra_step=True,
        )

    # The log includes a blank line between each commit that we need to
    # strip out.
    got_change_ids = [line for line in log_step.stdout.splitlines() if line]

    diff = list(
        difflib.unified_diff(want_change_ids, got_change_ids[: len(want_change_ids)])
    )
    if diff:
        log_step.presentation.status = api.step.FAILURE
        log_step.presentation.logs["diff (-want +got)"] = diff
        raise api.step.StepFailure("test case failed")


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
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
