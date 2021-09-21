# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

from RECIPE_MODULES.fuchsia.symbolize.api import SYMBOLIZER_TIMEOUT_SECS

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/status_check",
    "fuchsia/symbolize",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    "build_id_dirs": Property(
        kind=list, help="Passed through symbolizer.__call__().", default=()
    ),
    "debug_symbol_url": Property(
        kind=str, help="Passed through symbolizer.__call__().", default=None
    ),
    "use_old_symbolizer": Property(
        kind=bool, help="Whether to use the old symbolizer.", default=False
    ),
}


def RunSteps(api, build_id_dirs, debug_symbol_url, use_old_symbolizer):
    # Need to nest because symbolize requires a parent step. (The parent
    # step does not need to be read in but is required nonetheless.)
    with api.step.nest("nest") as presentation:
        presentation.logs["symbolized log"] = api.symbolize(
            symbolizer_tool="symbolizer-tool",
            data="blah\nblah\n",
            build_id_dirs=build_id_dirs,
            debug_symbol_url=debug_symbol_url,
            json_output="path/to/symbolizer-output.json",
            use_old_symbolizer=use_old_symbolizer,
            llvm_symbolizer="llvm-symbolizer" if use_old_symbolizer else None,
        )


def GenTests(api):
    yield api.status_check.test("debug_symbol_url") + api.properties(
        debug_symbol_url="gs://artifacts/debug", use_old_symbolizer=True
    )

    yield api.status_check.test("build_id_dirs") + api.properties(
        build_id_dirs=list("abcde")
    )

    yield (
        api.status_check.test("failure", status="infra_failure")
        + api.properties(debug_symbol_url="gs://artifacts/debug")
        + api.step_data("nest.symbolize logs", retcode=1)
    )

    yield (
        api.status_check.test("timeout")
        + api.properties(debug_symbol_url="gs://artifacts/debug")
        + api.step_data(
            "nest.symbolize logs", times_out_after=SYMBOLIZER_TIMEOUT_SECS + 1
        )
    )
