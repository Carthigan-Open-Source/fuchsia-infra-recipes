# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property


DEPS = [
    "fuchsia/ninja",
    "fuchsia/status_check",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
]

PROPERTIES = {
    # TODO(fxb/36581): when true everywhere, delete
    "enforce_ninja_converges": Property(
        kind=bool,
        help="Whether a second run of Ninja indicating that there is remaining work to do is considered a step failure",
        default=True,
    ),
}


def RunSteps(api, enforce_ninja_converges):
    api.ninja.set_path(api.path["start_dir"].join("ninja"))
    api.ninja(
        build_dir=api.path["start_dir"].join("build"),
        targets=["//foo", "//bar"],
        job_count=42,
        build_file=api.path["start_dir"].join("build.ninja"),
        fail_threshold=2,
        verbose=True,
        tool="deps",
        stdout=api.raw_io.output_text(),
        enforce_ninja_converges=enforce_ninja_converges,
    )


def GenTests(api):
    yield api.status_check.test("basic")
    yield api.status_check.test("fail", status="failure") + api.step_data(
        "ninja", retcode=1
    )

    # Ninja not converging is a failure
    yield (
        api.status_check.test("noop_failure", status="failure")
        # api.status_check.test("noop_failure", status="failure")
        + api.step_data(
            "ninja confirm no-op",
            api.raw_io.stream_output("ninja explain: blah is dirty"),
        )
    )

    # Ninja not converging is a warning if not enforced
    yield (
        api.status_check.test("noop_warning")
        + api.step_data(
            "ninja confirm no-op",
            api.raw_io.stream_output("ninja explain: blah is dirty"),
        )
        + api.properties(enforce_ninja_converges=False)
    )
