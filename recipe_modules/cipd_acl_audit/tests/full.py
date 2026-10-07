# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb
from PB.recipe_modules.fuchsia.cipd_acl_audit.options import Options

DEPS = [
    "fuchsia/cipd_acl_audit",
    "recipe_engine/properties",
]

PROPERTIES = Options

Rule = Options.Rule


def RunSteps(api: recipe_api.RecipeScriptApi, props: Options) -> result_pb.RawResult:
    evaluation = api.cipd_acl_audit(props)
    return api.cipd_acl_audit.raw_result(evaluation)


def GenTests(
    api: recipe_test_api.RecipeTestApi,
) -> Iterator[recipe_test_api.TestData]:
    grant = api.cipd_acl_audit.grant
    scan = api.cipd_acl_audit.scan
    result = api.cipd_acl_audit.prefix_result
    options = api.cipd_acl_audit.options
    exception = api.cipd_acl_audit.exception

    admins = ["group:administrators"]
    public = ["group:all", "group:googlers"]
    pigweed = options({"pigweed": False}, owner_groups=admins, public_principals=public)

    clean_pigweed = [
        grant("", "READER", "group:all"),
        grant("pigweed", "OWNER", "group:administrators"),
        grant(
            "pigweed/tools/foo",
            "WRITER",
            "user:pigweed-builder@pigweed.iam.gserviceaccount.com",
        ),
    ]

    # Also covers the root READER grant, which is fine on a public prefix.
    yield (
        api.test("clean_pass")
        + api.properties(pigweed)
        + scan({"pigweed": clean_pigweed})
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # No prefixes configured.
    yield (
        api.test("no_prefixes_fails")
        + api.properties(options({}, owner_groups=admins, public_principals=public))
        + api.post_process(post_process.DoesNotRun, "audit cipd acls")
        + api.expect_status("FAILURE")
        + api.post_process(post_process.SummaryMarkdownRE, "no prefixes configured")
        + api.post_process(post_process.DropExpectation)
    )

    # A human with WRITER.
    yield (
        api.test("human_privilege")
        + api.properties(pigweed)
        + scan({"pigweed": [grant("pigweed/pkg", "WRITER", "user:dev@google.com")]})
        + api.expect_status("FAILURE")
        + api.post_process(
            post_process.StepTextContains, "audit cipd acls", ["1 violation(s)"]
        )
        + api.post_process(post_process.DropExpectation)
    )

    # A service account OWNER, plus an OWNER group that is not permitted.
    yield (
        api.test("owner_violations")
        + api.properties(pigweed)
        + scan(
            {
                "pigweed": [
                    grant(
                        "pigweed/pkg",
                        "OWNER",
                        "user:bot@pigweed.iam.gserviceaccount.com",
                    ),
                    grant("pigweed/pkg", "OWNER", "group:some-random-group"),
                ]
            }
        )
        + api.expect_status("FAILURE")
        + api.post_process(
            post_process.StepTextContains, "audit cipd acls", ["2 violation(s)"]
        )
        + api.post_process(post_process.DropExpectation)
    )

    # A top-level group WRITER is both a broad writer and a group writer, and
    # is reported once per rule rather than only the first match.
    yield (
        api.test("multiple_rules_per_grant")
        + api.properties(pigweed)
        + scan({"pigweed": [grant("pigweed", "WRITER", "group:some-writers")]})
        + api.expect_status("FAILURE")
        + api.post_process(
            post_process.StepTextContains, "audit cipd acls", ["2 violation(s)"]
        )
        + api.post_process(post_process.DropExpectation)
    )

    # An exception names one path, so the same account on a sibling prefix is
    # still reported.
    builder = "user:cipd-builder@fuchsia-infra.iam.gserviceaccount.com"
    yield (
        api.test("broad_writer_excused_on_one_prefix_only")
        + api.properties(
            options(
                {"fuchsia": False, "fuchsia_internal": True},
                owner_groups=admins,
                exceptions=[exception(Rule.BROAD_WRITER, "fuchsia", builder)],
                fail_on_violation=False,
            )
        )
        + scan(
            {
                "fuchsia": [grant("fuchsia", "WRITER", builder)],
                "fuchsia_internal": [grant("fuchsia_internal", "WRITER", builder)],
            }
        )
        + api.post_process(
            post_process.StepTextContains, "audit cipd acls", ["1 violation(s)"]
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    doxygen = "pigweed/third_party/doxygen"
    cipd_access = "group:project-pigweed-cipd-access"
    yield (
        api.test("group_writer_excused")
        + api.properties(
            options(
                {"pigweed": False},
                owner_groups=admins,
                exceptions=[exception(Rule.GROUP_WRITER, doxygen, cipd_access)],
            )
        )
        + scan({"pigweed": [grant(doxygen, "WRITER", cipd_access)]})
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Whether a prefix is private comes from the options, not from its name: the
    # public prefix is not flagged even though the path says "internal".
    libs10 = "pigweed_internal/libs10"
    yield (
        api.test("internal_leak")
        + api.properties(
            options(
                {"pigweed_internal": True, "pigweed": False},
                owner_groups=admins,
                public_principals=public,
            )
        )
        + scan(
            {
                "pigweed_internal": [grant(libs10, "READER", "group:googlers")],
                "pigweed": [grant("pigweed/internal-tools", "READER", "group:all")],
            }
        )
        + api.expect_status("FAILURE")
        + api.post_process(
            post_process.StepTextContains, "audit cipd acls", ["1 violation(s)"]
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("internal_leak_excused")
        + api.properties(
            options(
                {"pigweed_internal": True},
                owner_groups=admins,
                public_principals=public,
                exceptions=[exception(Rule.INTERNAL_LEAK, libs10, "group:googlers")],
            )
        )
        + scan({"pigweed_internal": [grant(libs10, "READER", "group:googlers")]})
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("permitted_owner_group")
        + api.properties(options({"pigweed": False}, owner_groups=["group:custom"]))
        + scan({"pigweed": [grant("pigweed", "OWNER", "group:custom")]})
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # An empty listing usually means lost read access, not an empty prefix.
    yield (
        api.test("empty_prefix")
        + api.properties(pigweed)
        + scan({"pigweed": result(package_count=0)})
        + api.expect_status("FAILURE")
        + api.post_process(
            post_process.StepTextContains, "audit cipd acls", ["1 violation(s)"]
        )
        + api.post_process(post_process.DropExpectation)
    )

    # A prefix the scanner dropped entirely is treated the same way.
    yield (
        api.test("missing_prefix")
        + api.properties(pigweed)
        + scan({})
        + api.expect_status("FAILURE")
        + api.post_process(post_process.DropExpectation)
    )

    # cipd failures only warn: the audit is periodic, so a transient error is
    # picked up by the next run.
    yield (
        api.test("scan_errors_warn")
        + api.properties(pigweed)
        + scan(
            {"pigweed": result(clean_pigweed, errors=["acl-list pigweed/x: timeout"])}
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("no_fail_mode")
        + api.properties(
            options({"pigweed": False}, owner_groups=admins, fail_on_violation=False)
        )
        + scan({"pigweed": [grant("pigweed/pkg", "WRITER", "user:dev@google.com")]})
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # Non-default scan options, and the step's own default test data.
    yield (
        api.test("no_hidden")
        + api.properties(
            options({"pigweed": False}, owner_groups=admins, include_hidden=False)
        )
        + api.expect_status("FAILURE")
        + api.post_process(post_process.DropExpectation)
    )

    # An exception that no longer matches anything is reported but tolerated...
    stale = exception(Rule.GROUP_WRITER, "pigweed/gone", "group:gone")
    yield (
        api.test("unused_exception_is_reported")
        + api.properties(
            options({"pigweed": False}, owner_groups=admins, exceptions=[stale])
        )
        + scan({"pigweed": clean_pigweed})
        + api.post_process(
            post_process.LogContains,
            "audit cipd acls",
            "unused exceptions",
            ["[GROUP_WRITER] pigweed/gone: group:gone"],
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    # ...unless the caller asks for the list to be kept tight.
    yield (
        api.test("unused_exception_can_fail")
        + api.properties(
            options(
                {"pigweed": False},
                owner_groups=admins,
                exceptions=[stale],
                fail_on_unused_exception=True,
            )
        )
        + scan({"pigweed": clean_pigweed})
        + api.expect_status("FAILURE")
        + api.post_process(post_process.DropExpectation)
    )
