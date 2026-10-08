# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for periodically auditing CIPD ACLs.

Which prefixes to audit and which findings are accepted both come from the
builder definition; see the cipd_acl_audit recipe module's options.proto.
"""

from __future__ import annotations

from collections.abc import Iterator

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.cipd_acl_audit import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/cipd_acl_audit",
    "fuchsia/raw_result",
    "recipe_engine/properties",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(
    api: recipe_api.RecipeScriptApi, props: InputProperties
) -> result_pb2.RawResult | None:
    evaluation = api.cipd_acl_audit(props.cipd_acl_audit_options)
    return api.cipd_acl_audit.raw_result(evaluation)


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    opts = api.cipd_acl_audit.options(
        prefixes={"fuchsia": False},
        owner_groups=["group:administrators"],
    )

    yield (
        api.test("clean")
        + api.properties(InputProperties(cipd_acl_audit_options=opts))
        + api.cipd_acl_audit.scan(
            {
                "fuchsia": [
                    api.cipd_acl_audit.grant("fuchsia", "OWNER", "group:administrators")
                ]
            }
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("violation_fails_the_build")
        + api.properties(InputProperties(cipd_acl_audit_options=opts))
        + api.cipd_acl_audit.scan(
            {
                "fuchsia": [
                    api.cipd_acl_audit.grant(
                        "fuchsia/pkg", "WRITER", "user:dev@google.com"
                    )
                ]
            }
        )
        + api.expect_status("FAILURE")
        + api.post_process(post_process.StatusFailure)
        + api.post_process(post_process.DropExpectation)
    )
