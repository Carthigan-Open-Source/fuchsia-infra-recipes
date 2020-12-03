# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property
from RECIPE_MODULES.fuchsia.ninja.api import BUILDBUCKET_MAX_SUMMARY_SIZE


DEPS = [
    "fuchsia/ninja",
    "fuchsia/status_check",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
]

PROPERTIES = {
    "tool": Property(kind=str, help="Tool to run", default=None,),
    "timeout": Property(kind=int, help="ninja step timeout", default=None,),
}


def RunSteps(api, tool, timeout):
    api.ninja.set_path(api.path["start_dir"].join("ninja"))
    api.ninja(
        build_dir=api.path["start_dir"].join("build"),
        targets=["//foo", "//bar"],
        job_count=42,
        build_file=api.path["start_dir"].join("build.ninja"),
        fail_threshold=2,
        verbose=True,
        tool=tool,
        timeout=timeout,
        stdout=api.raw_io.output_text(),
    )


def GenTests(api):
    yield api.status_check.test("basic")

    yield api.status_check.test("fail", status="failure") + api.step_data(
        "ninja", retcode=1,
    )

    # Mock a very long failure summary (with a single very long line) so we
    # trigger the build summary truncation logic.
    mock_failure_line = "failed to build\n"
    count = (BUILDBUCKET_MAX_SUMMARY_SIZE / len(mock_failure_line)) + 1
    mock_failure_summary = mock_failure_line * count
    yield (
        api.status_check.test("long_failure_summary", status="failure")
        + api.step_data(
            "ninja",
            api.raw_io.output(mock_failure_summary, name="failure_raw_summary"),
            retcode=1,
        )
    )

    # Long lines should be truncated, and if truncating those lines brings the
    # summary under the Buildbucket limit, then all shorter lines should be
    # shown in full.
    mock_failure_cmd = "cmd "
    count = (BUILDBUCKET_MAX_SUMMARY_SIZE / len(mock_failure_cmd)) + 1
    yield (
        api.status_check.test("one_long_line_failure_summary", status="failure")
        + api.step_data(
            "ninja",
            api.raw_io.output(
                (mock_failure_cmd * count) + "\nfailed to build",
                name="failure_raw_summary",
            ),
            retcode=1,
        )
    )

    # Ninja not converging is a failure
    yield (
        api.status_check.test("noop_failure", status="failure")
        # api.status_check.test("noop_failure", status="failure")
        + api.step_data(
            "ninja confirm no-op",
            api.raw_io.stream_output("ninja: Entering directory"),
            api.raw_io.stream_output("ninja explain: blah is dirty", stream="stderr"),
        )
    )

    yield (
        api.status_check.test("noop_failure_with_known_path_platform_mac",)
        + api.step_data(
            "ninja confirm no-op",
            api.raw_io.stream_output("ninja: Entering directory"),
            api.raw_io.stream_output(
                "ninja explain: ../usr/bin/env is dirty", stream="stderr"
            ),
        )
        + api.platform.name("mac")
    )

    yield (
        api.status_check.test(
            "noop_failure_without_known_path_platform_mac", status="failure"
        )
        + api.step_data(
            "ninja confirm no-op",
            api.raw_io.stream_output("ninja: Entering directory"),
            api.raw_io.stream_output("ninja explain: blorp is dirty", stream="stderr"),
        )
        + api.platform.name("mac")
    )

    yield (api.status_check.test("tool") + api.properties(tool="graph"))

    yield api.status_check.test("timeout", status="infra_failure") + api.step_data(
        "ninja", times_out_after=2
    ) + api.properties(timeout=1)
