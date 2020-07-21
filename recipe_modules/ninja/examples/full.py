# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/ninja",
    "fuchsia/status_check",
    "recipe_engine/path",
    "recipe_engine/raw_io",
]


def RunSteps(api):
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
        enforce_ninja_converges=True,
    )


def GenTests(api):
    yield api.status_check.test("basic")
    yield api.status_check.test("fail", status="failure") + api.step_data(
        "ninja", retcode=1
    )
    yield (
        api.status_check.test("noop_failure", status="failure")
        # TODO(fxb/36581): fix outstanding issues and upgrade to error.
        # api.status_check.test("noop_failure", status="failure")
        + api.step_data(
            "ninja confirm no-op",
            api.raw_io.stream_output("ninja explain: blah is dirty"),
        )
    )
