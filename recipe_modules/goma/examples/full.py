# Copyright 2016 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/goma",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/step",
]


def RunSteps(api):
    api.goma.ensure()
    api.goma.ensure(canary=True)
    api.goma.set_path(api.goma.goma_dir)

    api.step(
        "gn",
        [
            "gn",
            "gen",
            "out/Release",
            "--args=use_goma=true goma_dir=%s" % api.goma.goma_dir,
        ],
    )

    with api.goma.build_with_goma():
        # build something using goma.
        api.step("echo goma jobs", ["echo", str(api.goma.jobs)])
        api.step("echo goma jobs second", ["echo", str(api.goma.jobs)])


def GenTests(api):
    for platform in ("linux", "mac", "win"):
        properties = {
            "buildername": "test_builder",
            "path_config": "swarmbucket",
        }

        yield (
            api.status_check.test(platform)
            + api.platform.name(platform)
            + api.properties.generic(**properties)
        )

    yield (
        api.status_check.test("linux_goma_dir")
        + api.platform.name("linux")
        + api.properties.generic(**properties)
        + api.goma(goma_dir="path/to/goma")
    )

    yield (
        api.status_check.test("linux_jobs")
        + api.platform.name("linux")
        + api.properties.generic(**properties)
        + api.goma(jobs=80)
    )

    yield (
        api.status_check.test("linux_deps_cache")
        + api.platform.name("linux")
        + api.properties.generic(**properties)
        + api.goma(deps_cache=True)
    )

    yield (
        api.status_check.test("linux_local_output_cache")
        + api.platform.name("linux")
        + api.properties.generic(**properties)
        + api.goma(local_output_cache=True)
    )

    yield (
        api.status_check.test("linux_non_default_server")
        + api.platform.name("linux")
        + api.properties.generic(**properties)
        + api.goma(server="goma.fuchsia.dev")
    )

    yield (
        api.status_check.test("linux_arbitrary_toolchain")
        + api.platform.name("linux")
        + api.properties.generic(**properties)
        + api.goma(enable_arbitrary_toolchains=True)
    )

    yield (
        api.status_check.test("linux_start_goma_failed", status="infra_failure")
        + api.platform.name("linux")
        + api.step_data("setup goma.start goma", retcode=1)
        + api.properties.generic(**properties)
    )

    yield (
        api.status_check.test("linux_stop_goma_failed", status="failure")
        + api.platform.name("linux")
        + api.step_data("teardown goma.stop goma", retcode=1)
        + api.properties.generic(**properties)
    )

    yield (
        api.status_check.test("linux_invalid_goma_jsonstatus")
        + api.platform.name("linux")
        + api.step_data("teardown goma.goma jsonstatus", api.json.output(data=None))
        + api.properties.generic(**properties)
    )

    yield (
        api.status_check.test("valid_buildname_and_build_id")
        + api.platform.name("linux")
        + api.buildbucket.try_build(project="test", builder="test")
    )

    yield (
        api.status_check.test("linux_use_http_proxy")
        + api.platform.name("linux")
        + api.properties.generic(**properties)
        + api.goma(
            server="rbe-prod1.endpoints.fuchsia-infra-goma-prod.cloud.goog",
            use_http2=True,
        )
    )
