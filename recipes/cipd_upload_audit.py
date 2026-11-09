# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for periodically auditing manual CIPD uploads.

Which prefixes to audit comes from the builder definition; see the
cipd_upload_audit recipe module's options.proto.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_engine import result as result_pb
from PB.recipes.fuchsia.cipd_upload_audit import InputProperties

from RECIPE_MODULES.fuchsia import (
    cipd_upload_audit as cipd_upload_audit_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd_upload_audit: cipd_upload_audit_module.API
    raw_result: raw_result_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    cipd_upload_audit: cipd_upload_audit_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> result_pb.RawResult | None:
    audit = api.cipd_upload_audit(props.cipd_upload_audit_options)
    return api.cipd_upload_audit.raw_result(audit)


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    props = InputProperties(
        cipd_upload_audit_options=api.cipd_upload_audit.options(["fuchsia"])
    )

    yield (
        api.test("regression_fails_the_build")
        + api.properties(props)
        + api.cipd_upload_audit.previous_state()
        + api.cipd_upload_audit.scan(
            {
                "fuchsia": [
                    api.cipd_upload_audit.upload("fuchsia/pkg", "user:dev@google.com")
                ]
            }
        )
        + api.expect_status("FAILURE")
        + api.post_process(post_process.DropExpectation)
    )
