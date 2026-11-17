# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from google.protobuf import json_format, struct_pb2

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.fxt.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import fxt as fxt_module
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    fxt: fxt_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    fxt: fxt_module.TEST_API
    properties: properties_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    bool sdk_mode = 1;
    bool piper_presubmit = 2;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    api.fxt.orchestrate_fxt_tests(
        "foo-bucket",
        "123456",
        package_overrides={
            "fuchsia_internal/sdk/google/linux-amd64": "1234/1647",
        },
        options=api.fxt.Options(
            use_staging_host=True,
            tap_projects=["tap-project1", "tap-project2"],
            guitar_config=json_format.ParseDict(
                {"projectfoo": "bar"}, struct_pb2.Struct()
            ),
            sdk_mode=props.sdk_mode,
            piper_presubmit=props.piper_presubmit,
        ),
        guitar_test_filter_exprs=["deps(//baz)"],
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("successful_tests") + api.fxt.orchestrate_fxt_tests()
    yield (
        api.test("failed_tests_sdk_mode", status="FAILURE")
        + api.properties(InputProperties(sdk_mode=True))
        + api.fxt.orchestrate_fxt_tests(success=False)
    )
    yield (
        api.test("piper_presubmit_success")
        + api.properties(InputProperties(sdk_mode=True, piper_presubmit=True))
        + api.fxt.orchestrate_fxt_tests(piper_presubmit=True)
    )
    yield (
        api.test("piper_presubmit_failure", status="FAILURE")
        + api.properties(InputProperties(sdk_mode=True, piper_presubmit=True))
        + api.fxt.orchestrate_fxt_tests(piper_presubmit=True, success=False)
    )
