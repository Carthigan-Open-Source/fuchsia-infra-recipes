# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.symbolize.tests.full import InputProperties

from RECIPE_MODULES.fuchsia import symbolize as symbolize_module
from RECIPE_MODULES.fuchsia.symbolize.api import SYMBOLIZER_TIMEOUT_SECS
from RECIPE_MODULES.recipe_engine import (
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    step: step_module.API
    symbolize: symbolize_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    // Passed through symbolizer.__call__().
    repeated string build_id_dirs = 1;

    // Passed through symbolizer.__call__().
    string debug_symbol_url = 2;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    # Need to nest because symbolize requires a parent step. (The parent
    # step does not need to be read in but is required nonetheless.)
    with api.step.nest("nest") as presentation:
        presentation.logs["symbolized log"] = api.symbolize(
            symbolizer_tool="symbolizer-tool",
            data="blah\nblah\n",
            build_id_dirs=props.build_id_dirs,
            debug_symbol_url=props.debug_symbol_url,
            json_output="path/to/symbolizer-output.json",
        )
        api.symbolize.in_place(
            symbolizer_tool="symbolizer-tool",
            paths=[],
            build_id_dirs=props.build_id_dirs,
            debug_symbol_url=props.debug_symbol_url,
        )
        if props.debug_symbol_url or props.build_id_dirs:
            api.symbolize.in_place(
                symbolizer_tool="symbolizer-tool",
                paths=[api.symbolize.m.path.start_dir / "foo.txt"],
                build_id_dirs=props.build_id_dirs,
                debug_symbol_url=props.debug_symbol_url,
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("debug_symbol_url") + api.properties(
        debug_symbol_url="gs://artifacts/debug"
    )

    yield api.test("build_id_dirs") + api.properties(build_id_dirs=list("abcde"))

    yield (
        api.test("failure", status="INFRA_FAILURE")
        + api.properties(debug_symbol_url="gs://artifacts/debug")
        + api.step_data("nest.symbolize logs", retcode=1)
    )

    yield (
        api.test("timeout")
        + api.properties(debug_symbol_url="gs://artifacts/debug")
        + api.step_data(
            "nest.symbolize logs", times_out_after=SYMBOLIZER_TIMEOUT_SECS + 1
        )
    )

    yield (
        api.test("in_place_failure", status="INFRA_FAILURE")
        + api.properties(debug_symbol_url="gs://artifacts/debug")
        + api.step_data("nest.symbolize logs (2)", retcode=1)
    )

    yield (
        api.test("in_place_timeout")
        + api.properties(debug_symbol_url="gs://artifacts/debug")
        + api.step_data(
            "nest.symbolize logs (2)", times_out_after=SYMBOLIZER_TIMEOUT_SECS + 5 + 1
        )
    )
