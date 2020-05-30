# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/raw_io",
]


def RunSteps(api):
    builds = api.buildbucket.collect_builds(
        build_ids=[
            123456789012345678,
            987654321098765432,
            112233445566778899,
            199887766554433221,
        ]
    )
    build = builds.values()[0]
    api.buildbucket_util.last_build(
        build.builder.project,
        build.builder.bucket,
        build.builder.builder,
        status=common_pb2.FAILURE,
    )

    # pylint: disable=pointless-statement
    api.buildbucket_util.is_tryjob
    api.buildbucket_util.id
    # pylint: enable=pointless-statement


def GenTests(api):
    yield (
        api.status_check.test("basic_tryjob")
        + api.buildbucket.build(api.buildbucket.ci_build_message(bucket="try"))
        + api.buildbucket.simulated_search_results([api.buildbucket.ci_build_message()])
    )

    yield (
        api.status_check.test("led_job")
        + api.properties(
            **{"$recipe_engine/led": {"led_run_id": "led/user_example.com/abc123"},}
        )
    )
