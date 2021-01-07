# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/status_check",
    "fuchsia/symbolize",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    "level": Property(
        kind=str, help="Passed through symbolizer.__call__().", default="up"
    ),
    "build_id_dirs": Property(
        kind=list, help="Passed through symbolizer.__call__().", default=()
    ),
    "debug_symbol_url": Property(
        kind=str, help="Passed through symbolizer.__call__().", default=None
    ),
}


def RunSteps(api, level, build_id_dirs, debug_symbol_url):
    # Need to nest because symbolize requires a parent step. (The parent
    # step does not need to be read in but is required nonetheless.)
    with api.step.nest("nest") as presentation:
        presentation.logs["symbolized log"] = api.symbolize(
            symbolize_tool="symbolize-tool",
            llvm_symbolizer="llvm-symbolizer",
            data="blah\nblah\n",
            level=level,
            build_id_dirs=build_id_dirs,
            debug_symbol_url=debug_symbol_url,
            json_output="path/to/symbolizer-output.json",
        )


def GenTests(api):
    yield api.status_check.test("debug_symbol_url") + api.properties(
        debug_symbol_url="gs://artifacts/debug"
    )

    yield api.status_check.test("build_id_dirs") + api.properties(
        build_id_dirs=list("abcde")
    )

    yield api.status_check.test("no_level") + api.properties(
        debug_symbol_url="gs://artifacts/debug", level=""
    )
