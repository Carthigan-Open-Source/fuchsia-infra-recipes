# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for processing PGO data.

# Execution overview

## Get build results

This recipe gets or triggers profile builders and collects the results.

## Checkout + Build

It creates a checkout and builds the generated files so that these
can be uploaded with the profile data to GCS.

## Process Profile Data

It collects the profile data from all the builders and merges them into a single indexed file and uploads these to CAS and CIPD.

## Optimize Build

A separate pgo recipe will optimize using the profiles to better optimize compiled code.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2
from PB.recipe_modules.recipe_engine.led.properties import (
    InputProperties as LedInputProperties,
)
from PB.recipes.fuchsia.fuchsia.profile import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    cas_util as cas_util_module,
    checkout as checkout_module,
    cipd_util as cipd_util_module,
    raw_result as raw_result_module,
    subbuild as subbuild_module,
    testing as testing_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    file as file_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
    swarming as swarming_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    cas_util: cas_util_module.API
    checkout: checkout_module.API
    cipd_util: cipd_util_module.API
    file: file_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    subbuild: subbuild_module.API
    swarming: swarming_module.API
    testing: testing_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API
    subbuild: subbuild_module.TEST_API
    swarming: swarming_module.TEST_API


PROPERTIES = InputProperties

# The property name for the list of test task ids run by a fuchsia builder.
TASK_IDS_PROPERTY = "test-swarming-task-ids"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    build_ids = list(props.child_build_ids)
    if not props.child_build_ids:
        with api.step.nest("get builders to launch") as pres:
            builder_names = props.profile_builders
            if not builder_names:
                pres.step_text = "no builders specified"
                return
        build_ids = get_builds(
            api,
            builder_names,
        )

    assert build_ids, "failed to get builds"
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest, remote=props.remote
    )

    # Need to run api.build.gen() to generate the tool_paths.json to access the
    # llvm tools.
    gn_results = api.build.gen(
        checkout=checkout,
        fint_params_path=props.fint_params_path,
    )

    with api.step.nest("collect builds"):
        subbuilds = api.subbuild.collect(build_ids)
        builds = [s.build_proto for s in subbuilds.values()]

    profile_file_list = []
    profile_inputs_tree = api.file.symlink_tree(api.path.mkdtemp("profile_inputs"))
    for b in builds:
        assert b is not None
        task_ids = get_output_property(b, TASK_IDS_PROPERTY)
        if not task_ids:
            continue
        # All tasks should have been completed, so there's no need to have a timeout.
        results = api.swarming.collect(
            "collect",
            list(task_ids),
            output_dir=api.path.mkdtemp("swarming"),
        )
        for result in results:
            if not result.success:
                continue
            assert result.name is not None
            with api.step.nest(
                f"process result for {api.testing.shard_name_from_task(result.name)}"
            ):
                results_dir = api.testing.extract_test_results(
                    step_name="extract",
                    task_result=result,
                )
                profile_inputs_tree.register_link(
                    target=results_dir,
                    linkname=profile_inputs_tree.root.joinpath(
                        f"{b.builder.builder}-{api.testing.shard_name_from_task(result.name)}"
                    ),
                )
                host_profiles = api.file.listdir(
                    "find host raw profiles",
                    results_dir.joinpath("llvm-profile"),
                    recursive=True,
                )
                target_profiles = api.file.listdir(
                    "find target raw profiles",
                    results_dir.joinpath("v2", "llvm-profile"),
                    recursive=True,
                )
                profile_file_list.extend(host_profiles)
                profile_file_list.extend(target_profiles)
                summary = api.file.read_json(
                    "read summary.json",
                    results_dir.joinpath("summary.json"),
                    test_data={
                        "tests": [
                            {
                                "name": "test1",
                                "output_dir": "test1_outdir",
                                "output_files": [
                                    "subdir/llvm-profile/profile1.profraw",
                                    "llvm-profile/profile2.profraw",
                                    "other_output_file",
                                ],
                            }
                        ]
                    },
                )
                # TODO(https://fxbug.dev/396241318): This is a hack to get the
                # profiles produced by performance tests which are host tests
                # that run their own target tests and thus botanist has no way
                # of knowing where the profiles are. We can look for these paths
                # among the output_files of each test. Remove once we figure out
                # a better way to collect these profiles.
                for test in summary.get("tests", []):
                    for output_file in test.get("output_files"):
                        if "llvm-profile" in output_file.split("/"):
                            profile_file_list.append(
                                results_dir.joinpath(
                                    test.get("output_dir", ""), output_file
                                )
                            )

    profile_inputs_tree.create_links("create tree of profile inputs")
    api.cas_util.upload(profile_inputs_tree.root, step_name="upload profile inputs")

    # Upload the profile to cas/cipd
    with api.step.nest("merge profile data and upload to CAS and CIPD"):
        profile_dir = api.path.mkdtemp("profdata")
        profile_path = profile_dir / "default.profdata"
        # TODO(fxbug.dev/124414): Rust and C/C++ use different versions of llvm in fuchsia builds.
        # It's possible the profile data & llvm-profdata tool are incompatible between versions.
        # For now only C/C++ code is instrumented in the fuchsia profile variant.
        # When Rust profiling is enabled the data should be merged separately with the
        # corresponding Rust llvm-profdata tool.
        cmd = [
            gn_results.tool("llvm-profdata"),
            "merge",
            "-o",
            profile_path,
            "--failure-mode=any",
        ]
        cmd.extend(profile_file_list)
        api.step("llvm-profdata merge", cmd)

        if props.cipd_package:
            api.cipd_util.upload_package(
                props.cipd_package,
                profile_dir,
                search_tag={"git_revision": checkout.integration_base_revision},
            )

        api.cas_util.upload(profile_dir, [profile_path])


def get_output_property(build: build_pb2.Build, property_name: str) -> Any:
    property_value = None
    if property_name in build.output.properties:
        property_value = build.output.properties[property_name]
    return property_value


def get_builds(
    api: DEPS,
    builder_names: Iterable[str],
    properties: dict[str, Any] | None = None,
    step_name: str = "launch builders",
) -> list[str]:
    builders_to_launch = list(builder_names)
    with api.step.nest(step_name) as presentation:
        builds = api.subbuild.launch(
            builders_to_launch,
            presentation,
            extra_properties=properties,
            hide_in_gerrit=False,
        )
    return [build.build_id for build in builds.values()]


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    collect_steps = api.step_data(
        "collect",
        api.swarming.collect(
            [
                api.swarming.task_result(
                    id="610",
                    name="Linux",
                    outputs=["out/path/to/output/file"],
                ),
                api.swarming.task_result(
                    id="710",
                    failure=True,
                    name="QEMU",
                    outputs=["out/path/to/output/file"],
                ),
                api.swarming.task_result(
                    id="810",
                    name="QEMU-(2)",
                    outputs=["out/summary.json", "serial_log.txt"],
                ),
                api.swarming.task_result(
                    id="910",
                    name="QEMU-(3)",
                    outputs=["out/summary.json"],
                ),
            ]
        ),
    )

    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "manifest": "minimal",
            "remote": "https://fuchsia.googlesource.com/manifest",
            "fint_params_path": "fint_params/profile.textproto",
            "profile_builders": [
                "profile-builder",
                "profile-builder2",
            ],
        }
        props.update(kwargs)
        led = props.pop("$recipe_engine/led", None)
        ret = api.properties(InputProperties(**props))
        if led is not None:
            ret += api.properties(**{"$recipe_engine/led": led})
        return ret

    profile_build = api.subbuild.ci_build_message(
        build_id=8945511751514863184,
        builder="profile-builder",
        output_props={
            "test-swarming-task-ids": ["610", "710", "810", "910"],
        },
        status="SUCCESS",
    )
    profile_led_build = api.subbuild.ci_build_message(
        builder="profile-builder",
        output_props={
            "test-swarming-task-ids": ["610", "710", "810", "910"],
        },
        input_props={
            "$recipe_engine/led": {
                "led_run_id": "led/user_example.com/abc123",
            },
        },
        status="SUCCESS",
    )
    profile_build_without_tasks = api.subbuild.ci_build_message(
        build_id=8945511751514863185,
        builder="profile-builder2",
        status="SUCCESS",
    )
    profile_build_with_infra_failure = api.subbuild.ci_build_message(
        build_id=8945511751514863186,
        builder="profile-builder3",
        status="INFRA_FAILURE",
    )
    profile_build_with_infra_failure.summary_markdown = "raised infra failure"
    profile_build_with_failure = api.subbuild.ci_build_message(
        build_id=8945511751514863187,
        builder="profile-builder4",
        status="FAILURE",
    )
    profile_build_with_failure.summary_markdown = "failed to build fuchsia"

    yield (
        api.buildbucket_util.test("default", tryjob=False)
        + properties(cipd_package="fuchsia/instrumentation/profile/test")
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[profile_build, profile_build_without_tasks],
            launch_step="launch builders",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("default_cas", tryjob=False)
        + properties()
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[profile_build, profile_build_without_tasks],
            launch_step="launch builders",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("empty_profile_builder_list", tryjob=False)
        + properties(profile_builders=[])
    )

    yield (
        api.buildbucket_util.test("default_led", tryjob=True)
        + properties(
            **{
                "$recipe_engine/led": LedInputProperties(
                    led_run_id="led/user_example.com/abc123",
                )
            }
        )
        + collect_steps
        + api.subbuild.child_build_steps(
            builds=[profile_led_build, profile_build_without_tasks],
            launch_step="launch builders",
            collect_step="collect builds",
        )
    )

    yield (
        api.buildbucket_util.test("led_with_child_build_ids", tryjob=True)
        + properties(
            child_build_ids=["8945511751514863184", "8945511751514863185"],
            **{
                "$recipe_engine/led": LedInputProperties(
                    led_run_id="led/user_example.com/abc123",
                )
            },
        )
        + collect_steps
        + api.buildbucket.simulated_collect_output(
            step_name="collect builds.collect",
            builds=[profile_build, profile_build_without_tasks],
        )
    )
