# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb
from PB.recipe_modules.fuchsia.cipd_upload_audit.options import Options

from RECIPE_MODULES.fuchsia import cipd_upload_audit as cipd_upload_audit_module
from RECIPE_MODULES.fuchsia.cipd_upload_audit.test_api import DAY, NOW
from RECIPE_MODULES.recipe_engine import properties as properties_module

PROPERTIES = Options

AUDIT = "audit cipd uploads"
ERRORS = f"{AUDIT}.scan errors"
REGRESSIONS = f"{AUDIT}.regressions"
UPLOADS = f"{AUDIT}.manual uploads"
RECORD_STATE = f"{AUDIT}.record state"
SCAN = f"{AUDIT}.scan cipd uploads"

HUMAN = "user:dev@google.com"
LEGACY = "user:old-builder@fuchsia-infra.iam.gserviceaccount.com"


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd_upload_audit: cipd_upload_audit_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    cipd_upload_audit: cipd_upload_audit_module.TEST_API
    properties: properties_module.TEST_API


def RunSteps(api: DEPS, props: Options) -> result_pb.RawResult:
    audit = api.cipd_upload_audit(props)
    return api.cipd_upload_audit.raw_result(audit)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    audit_api = api.cipd_upload_audit
    upload = audit_api.upload
    error = audit_api.error
    result = audit_api.prefix_result
    scan = audit_api.scan
    previous_state = audit_api.previous_state
    fuchsia = audit_api.options(["fuchsia"])

    def saved_state(
        human: Sequence[str] = (),
        legacy: Sequence[str] = (),
        by_prefix: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    ) -> recipe_test_api.TestData:
        if by_prefix is not None:
            expected = {
                prefix: {
                    "human": list(lists.get("human", ())),
                    "legacy": list(lists.get("legacy", ())),
                }
                for prefix, lists in by_prefix.items()
            }
        else:
            expected = {"fuchsia": {"human": list(human), "legacy": list(legacy)}}
        return api.post_process(
            post_process.PropertyMatchesCallable,
            "state",
            lambda check, value: check(json.loads(value) == expected),
        )

    def scan_input(
        max_age_days: int | None = None, **expected: object
    ) -> recipe_test_api.TestData:
        """Asserts fields of the JSON input passed to the scan script.

        The simulated clock advances as steps run, so the cutoff is checked to
        be max_age_days before the start time, give or take a minute.
        """

        def check_input(check, steps):
            cmd = steps[SCAN].cmd
            payload = {}
            if check("--input" in cmd):
                payload = json.loads(cmd[cmd.index("--input") + 1])
            for key, value in expected.items():
                check(payload.get(key) == value)
            if max_age_days is not None:
                cutoff = payload.get("cutoff", 0)
                check(abs(cutoff - (NOW - max_age_days * DAY)) < 60)

        return api.post_check(check_input)

    yield (
        api.test("no_prefixes")
        + api.properties(audit_api.options([]))
        + api.expect_status("FAILURE")
        + api.post_process(post_process.SummaryMarkdownRE, "no prefixes configured")
        + api.post_process(post_process.DropExpectation)
    )

    # With nothing to compare against, the first run only records what it saw.
    yield (
        api.test("first_run_records_baseline")
        + api.properties(fuchsia)
        + scan({"fuchsia": [upload("fuchsia/a", HUMAN)]})
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DoesNotRun, REGRESSIONS)
        + api.post_process(post_process.StepWarning, f"{UPLOADS}.fuchsia/a")
        + api.post_process(post_process.SummaryMarkdownRE, "only records a baseline")
        + saved_state(human=["fuchsia/a"])
        + api.post_process(post_process.DropExpectation)
    )

    # A package already reported by the previous run is listed again but does
    # not fail the build.
    yield (
        api.test("known_upload_passes")
        + api.properties(fuchsia)
        + previous_state(human=["fuchsia/a"])
        + scan({"fuchsia": [upload("fuchsia/a", HUMAN)]})
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DoesNotRun, REGRESSIONS)
        + api.post_process(post_process.StepWarning, f"{UPLOADS}.fuchsia/a")
        + api.post_process(
            post_process.LogContains,
            f"{UPLOADS}.fuchsia/a",
            "uploads",
            [f"uploaded by {HUMAN} on 2012-05-13 (human)"],
        )
        + api.post_process(
            post_process.SummaryMarkdown,
            "Packages with manual uploads in the past 90 days: 1 by humans, "
            "0 by legacy service accounts.",
        )
        + scan_input(prefixes=["fuchsia"], max_age_days=90)
        + saved_state(human=["fuchsia/a"])
        + api.post_process(post_process.DropExpectation)
    )

    # A package whose manual uploads aged out of the window drops out of the
    # saved state so a future manual upload will be flagged again.
    yield (
        api.test("aged_out_upload_drops_from_state")
        + api.properties(fuchsia)
        + previous_state(human=["fuchsia/old"])
        + scan({"fuchsia": []})
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DoesNotRun, REGRESSIONS)
        + api.post_process(post_process.DoesNotRun, UPLOADS)
        + saved_state()
        + api.post_process(post_process.DropExpectation)
    )

    # Adding a new prefix to an existing builder records a baseline for the new
    # prefix without flagging its existing manual uploads as regressions.
    yield (
        api.test("new_prefix_records_baseline")
        + api.properties(audit_api.options(["fuchsia", "fuchsia_internal"]))
        + previous_state(human=["fuchsia/a"])
        + scan(
            {
                "fuchsia": [upload("fuchsia/a", HUMAN)],
                "fuchsia_internal": [upload("fuchsia_internal/b", HUMAN)],
            }
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DoesNotRun, REGRESSIONS)
        + saved_state(
            by_prefix={
                "fuchsia": {"human": ["fuchsia/a"]},
                "fuchsia_internal": {"human": ["fuchsia_internal/b"]},
            }
        )
        + api.post_process(post_process.DropExpectation)
    )

    # Packages new to either list are regressions, grouped by package. A
    # package already on the human list regresses only for the legacy list.
    yield (
        api.test("new_uploads_are_regressions")
        + api.properties(fuchsia)
        + previous_state(human=["fuchsia/known"])
        + scan(
            {
                "fuchsia": [
                    upload("fuchsia/known", HUMAN),
                    upload("fuchsia/known", LEGACY),
                    upload("fuchsia/new.pkg", HUMAN),
                    upload("fuchsia/new.pkg", LEGACY),
                ]
            }
        )
        + api.expect_status("FAILURE")
        + api.post_process(
            post_process.StepTextEquals,
            f"{REGRESSIONS}.fuchsia/known",
            "newly uploaded by: legacy service account",
        )
        + api.post_process(
            post_process.StepTextEquals,
            f"{REGRESSIONS}.fuchsia/new_pkg",
            "newly uploaded by: human, legacy service account",
        )
        + api.post_process(post_process.MustRun, f"{UPLOADS}.fuchsia/known")
        + api.post_process(
            post_process.SummaryMarkdown,
            "2 package(s) newly uploaded by a human or a legacy service account:\n"
            f"* `fuchsia/known (legacy service account): {HUMAN}, {LEGACY}`\n"
            f"* `fuchsia/new.pkg (human, legacy service account): {HUMAN}, {LEGACY}`\n"
            "\n"
            "Packages with manual uploads in the past 90 days: 2 by humans, "
            "2 by legacy service accounts.",
        )
        + saved_state(
            human=["fuchsia/known", "fuchsia/new.pkg"],
            legacy=["fuchsia/known", "fuchsia/new.pkg"],
        )
        + api.post_process(post_process.DropExpectation)
    )

    # The summary lists a bounded number of regressions.
    many = [upload(f"fuchsia/pkg{i:02}", HUMAN) for i in range(25)]
    yield (
        api.test("many_regressions_are_truncated")
        + api.properties(fuchsia)
        + previous_state()
        + scan({"fuchsia": many})
        + api.expect_status("FAILURE")
        + api.post_process(post_process.SummaryMarkdownRE, r"\.\.\.and 5 more")
        + api.post_process(post_process.DropExpectation)
    )

    # A package that could not be queried keeps its previous lists instead of
    # dropping off them and coming back as a regression.
    yield (
        api.test("scan_errors_carry_over_state")
        + api.properties(fuchsia)
        + previous_state(human=["fuchsia/flaky"])
        + scan(
            {
                "fuchsia": result(
                    package_count=100,
                    errors=[error("fuchsia/flaky"), error("fuchsia/other")],
                )
            }
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.StepWarning, ERRORS)
        + api.post_process(post_process.StepWarning, AUDIT)
        + api.post_process(
            post_process.LogEquals,
            AUDIT,
            "carried over from previous state",
            "fuchsia/flaky",
        )
        + api.post_process(post_process.DoesNotRun, UPLOADS)
        + saved_state(human=["fuchsia/flaky"])
        + api.post_process(post_process.DropExpectation)
    )

    # Too many failed queries in any prefix gives up without saving state,
    # even when the error ratio across all prefixes combined is under 10%.
    yield (
        api.test("too_many_errors_in_one_prefix")
        + api.properties(audit_api.options(["fuchsia", "fuchsia_internal"]))
        + previous_state()
        + scan(
            {
                "fuchsia": result(package_count=100),
                "fuchsia_internal": result(
                    package_count=5,
                    errors=[error("fuchsia_internal/a")],
                ),
            }
        )
        + api.expect_status("INFRA_FAILURE")
        + api.post_process(
            post_process.SummaryMarkdownRE,
            "could not query 1 of 5 packages under fuchsia_internal",
        )
        + api.post_process(post_process.DoesNotRun, RECORD_STATE)
        + api.post_process(post_process.DropExpectation)
    )

    # Exactly MAX_ERROR_RATIO of the packages failing is still tolerated.
    yield (
        api.test("error_ratio_at_limit_passes")
        + api.properties(fuchsia)
        + previous_state()
        + scan({"fuchsia": result(package_count=10, errors=[error("fuchsia/a")])})
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.StepWarning, ERRORS)
        + api.post_process(post_process.StepWarning, AUDIT)
        + api.post_process(post_process.MustRun, RECORD_STATE)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("list_error")
        + api.properties(fuchsia)
        + scan({"fuchsia": result(list_error="permission denied")})
        + api.expect_status("INFRA_FAILURE")
        + api.post_process(
            post_process.SummaryMarkdownRE, "could not list fuchsia: permission denied"
        )
        + api.post_process(post_process.DoesNotRun, RECORD_STATE)
        + api.post_process(post_process.DropExpectation)
    )

    # An empty listing usually means lost read access, not an empty prefix.
    yield (
        api.test("empty_prefix")
        + api.properties(fuchsia)
        + scan({"fuchsia": result(package_count=0)})
        + api.expect_status("INFRA_FAILURE")
        + api.post_process(post_process.SummaryMarkdownRE, "fuchsia listed no packages")
        + api.post_process(post_process.DoesNotRun, RECORD_STATE)
        + api.post_process(post_process.DropExpectation)
    )

    # A prefix the scanner dropped entirely is treated the same way. Also
    # covers the scan step's own default test data.
    yield (
        api.test("missing_prefix")
        + api.properties(fuchsia)
        + api.expect_status("INFRA_FAILURE")
        + api.post_process(post_process.SummaryMarkdownRE, "missing from scan output")
        + api.post_process(post_process.DropExpectation)
    )
