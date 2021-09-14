# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/ninja",
    "fuchsia/status_check",
    "recipe_engine/path",
]

TIMEOUT_SECS = 1


def RunSteps(api):
    api.ninja.build(
        build_dir=api.path["start_dir"].join("build"),
        targets=["//foo", "//bar"],
        job_count=42,
        timeout=TIMEOUT_SECS,
    )


def GenTests(api):
    yield api.status_check.test("basic")

    yield api.status_check.test("fail", status="failure") + api.step_data(
        "ninja", retcode=1
    )

    yield api.status_check.test("timeout", status="infra_failure") + api.step_data(
        "ninja", times_out_after=TIMEOUT_SECS + 1
    )
