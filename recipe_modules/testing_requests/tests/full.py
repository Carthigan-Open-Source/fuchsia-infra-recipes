# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.fuchsia.dev.fuchsia.tools.integration.fint.proto import (
    set_artifacts as fint_set_artifacts_pb2,
)
from PB.recipe_modules.fuchsia.testing_requests.tests.full import InputProperties
from PB.recipes.fuchsia.fuchsia.spec import Fuchsia

from RECIPE_MODULES.fuchsia import (
    artifacts as artifacts_module,
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    emu as emu_module,
    git as git_module,
    testing_requests as testing_requests_module,
    testsharder as testsharder_module,
)
from RECIPE_MODULES.recipe_engine import (
    assertions as assertions_module,
    buildbucket as buildbucket_module,
    json as json_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
    swarming as swarming_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifacts: artifacts_module.API
    assertions: assertions_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    emu: emu_module.API
    json: json_module.API
    path: path_module.API
    step: step_module.API
    testing_requests: testing_requests_module.API
    testsharder: testsharder_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    git: git_module.TEST_API
    properties: properties_module.TEST_API
    swarming: swarming_module.TEST_API
    testing_requests: testing_requests_module.TEST_API


INLINE_PROPERTIES_PROTO = """
message InputProperties {
    // Hash for which build artifact may be downloaded.
    string build_artifact_hash = 1;

    // Passed through to spec field Fuchsia.Test.device_type.
    string device_type = 2;

    // Inverted and passed through to spec field Fuchsia.Test.pave.
    bool no_pave = 3;

    // Passed through to spec field Fuchsia.Test.pool.
    string pool = 4;

    // The product configuration of the build.
    string product = 5;

    // target CPU for build.
    string target_arch = 6;

    // Passed through to spec field Fuchsia.Test.timeout_secs.
    int32 task_timeout_secs = 7;

    // Whether to run GCE shards.
    bool test_on_gce = 8;

    // GN variants.
    repeated string variants = 9;

    // experiments to enable.
    repeated string experiments = 11;

    // Whether to use a product bundle from the shard.
    bool use_product_bundle = 13;

    // Whether to use TCG (as opposed to KVM).
    bool use_tcg = 14;

    // Which integration remote (Git URL) to use.
    string remote = 15;

    // Copies of parameter definitions from the real recipes/fuchsia/spec.proto
    // file.
    string catapult_dashboard_master = 16;
    string catapult_dashboard_bot = 17;
    bool perf_publish_multi_device_builder = 18;
    string host_device_type = 19;

    // Whether the first shard contains only tests that produce performance
    // results.
    bool is_perf = 20;
}
"""

PROPERTIES = InputProperties


def RunSteps(api: DEPS, props: InputProperties) -> None:
    props.build_artifact_hash = props.build_artifact_hash or "abc"
    props.device_type = props.device_type or "QEMU"
    props.pool = props.pool or "fuchsia.tests"
    props.product = props.product or "products/foo.gni"
    props.target_arch = props.target_arch or "x64"
    props.remote = props.remote or "sso://turquoise-internal/integration"

    pave = not props.no_pave
    unit_tests(api)

    # Intended to be a minimal amount of code to create a valid FuchsiaBuildResults object.
    checkout_root = api.path.start_dir
    checkout = api.checkout.FuchsiaCheckoutResults(
        root_dir=checkout_root,
        project="integration",
        snapshot_file=api.path.start_dir / "snapshot",
        release_branch=None,
        release_version="0.20200531.0.1",
        remote=props.remote,
        base_manifest_revision="abc123",
    )
    build_dir = checkout_root.joinpath("out", "not-default")
    gn_results = api.build.gn_results(
        build_dir,
        fint_set_artifacts=fint_set_artifacts_pb2.SetArtifacts(
            metadata=dict(
                variants=props.variants,
                product=props.product,
                target_arch=props.target_arch,
                board="boards/bar.gni",
                compilation_mode="release",
            ),
            experiment_specs=list(props.experiments),
            enabled_experiments=list(props.experiments),
        ),
    )
    build_results = api.build.build_results(
        checkout=checkout,
        build_dir=build_dir,
        gn_results=gn_results,
        images=[
            {
                "name": "zircon-a",
                "type": "zbi",
                "path": "fuchsia.zbi",
                "bootserver_pave": ["--boot"],
            }
        ],
    )

    # Configure context of uploaded artifacts for test task construction.
    api.artifacts.gcs_bucket = "fuchsia-artifacts"
    api.artifacts.namespace = str(api.buildbucket.build.id)

    test_spec = Fuchsia.Test(
        swarming_grace_period_secs=30,
        botanist_grace_period_secs=60,
        default_service_account="default_service_account",
        gce_mediator=Fuchsia.Test.GCEMediator(
            endpoint="gcem-endpoint",
            cloud_project="gcem-cloud-project",
            machine_shape="n2-standard-4",
        ),
        test_on_gce=props.test_on_gce,
        enable_sandboxing=True,
        catapult_dashboard_master=props.catapult_dashboard_master,
        catapult_dashboard_bot=props.catapult_dashboard_bot,
        perf_publish_multi_device_builder=props.perf_publish_multi_device_builder,
    )

    bot_dimensions = {"pool": props.pool}
    if props.host_device_type:
        bot_dimensions["host_device_type"] = props.host_device_type

    shards = (
        api.testsharder.Shard(
            "NAME",
            skippable=False,
            env_name=f"{props.device_type}-x64",
            tests=[
                {
                    "name": "TEST",
                    "label": "//path/to/test:test(//toolchain)",
                    "os": "linux",
                    "path": "/path/to/test",
                }
            ],
            deps=["path/to/a/dep"],
            dimensions={"device_type": props.device_type},
            expects_ssh=pave,
            service_account="foo@bar.com",
            timeout_secs=props.task_timeout_secs or 1800,
            is_boot_test=props.use_product_bundle,
            is_perf=props.is_perf,
            cipd_packages=[
                {
                    "name": "emu_package",
                    "version": "emu_version",
                    "subdir": "emu/bin",
                },
                {
                    "name": "edk2_package",
                    "version": "edk2_version",
                    "subdir": "edk2",
                },
            ],
            bot_dimensions=bot_dimensions,
            experiment_specs=list(props.experiments),
            enabled_experiments=list(props.experiments),
            relative_cwd="out/not-default",
            tests_json="NAME_tests.json",
            base_command=["./linux_x64/botanist", "run"],
            host_cpu="x64"
            if props.use_tcg or not api.emu.is_emulator_type(props.device_type)
            else props.target_arch,
            botanist_config=(
                "./NAME.botanist.json"
                if api.emu.is_emulator_type(props.device_type)
                else ""
            ),
        ),
        api.testsharder.Shard(
            "NAME2",
            skippable=False,
            env_name="Linux-x64",
            tests=[
                {
                    "name": "TEST2",
                    "label": "//path/to/test:test(//toolchain)",
                    "os": "linux",
                    "path": "/path/to/test",
                }
            ],
            deps=["path/to/a/dep"],
            dimensions={"os": "Linux"},
            expects_ssh=pave,
            service_account="foo@bar.com",
            timeout_secs=props.task_timeout_secs or 1800,
            bot_dimensions={"pool": props.pool},
            experiment_specs=list(props.experiments),
            enabled_experiments=list(props.experiments),
            relative_cwd="out/not-default",
            tests_json="NAME2_tests.json",
            base_command=["./linux_x64/botanist", "run"],
            host_cpu="x64",
        ),
    )
    task_requests = api.testing_requests.task_requests(
        shards, build_results, api.buildbucket.build, test_spec
    )

    task_requests_data = [r.to_jsonish() for r in task_requests]
    api.step.empty("task requests").presentation.logs["requests"] = api.json.dumps(
        task_requests_data, indent=2
    )


def unit_tests(api: DEPS) -> None:
    assert api.testing_requests._get_catapult_dashboard_env_vars(
        "example.fuchsia.global.ci", "example-core.x64-nuc", "refs/heads/main"
    ) == {
        "CATAPULT_DASHBOARD_MASTER": "example.fuchsia.global.ci",
        "CATAPULT_DASHBOARD_BOT": "example-core.x64-nuc",
    }

    assert api.testing_requests._get_catapult_dashboard_env_vars(
        "example.fuchsia.global.ci",
        "example-core.x64-nuc",
        "refs/heads/releases/releasefoo",
    ) == {
        "CATAPULT_DASHBOARD_MASTER": "example.fuchsia.global.ci.releasefoo",
        "CATAPULT_DASHBOARD_BOT": "example-core.x64-nuc",
    }

    assert (
        api.testing_requests._get_catapult_dashboard_env_vars(
            "example.fuchsia.global.ci",
            "example-core.x64-nuc",
            "refs/heads/otherbranch",
        )
        == {}
    )

    # If Catapult upload names are not specified in the infra spec, the env
    # vars should not get set.
    assert (
        api.testing_requests._get_catapult_dashboard_env_vars("", "", "refs/heads/main")
        == {}
    )
    assert (
        api.testing_requests._get_catapult_dashboard_env_vars(
            "", "", "refs/heads/releases/releasefoo"
        )
        == {}
    )
    assert (
        api.testing_requests._get_catapult_dashboard_env_vars(
            "", "", "refs/heads/otherbranch"
        )
        == {}
    )

    # Test that the function raises an exception if only one of the two
    # parameters is provided.
    with api.assertions.assertRaises(ValueError):
        api.testing_requests._get_catapult_dashboard_env_vars(
            "global.ci", "", "refs/heads/main"
        )
    with api.assertions.assertRaises(ValueError):
        api.testing_requests._get_catapult_dashboard_env_vars(
            "", "core.x64-nuc", "refs/heads/main"
        )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    # For coverage
    api.testing_requests.task_requests_step_data(
        [api.swarming.example_task_request_jsonish()], ""
    )

    yield (
        api.buildbucket_util.test("not_emu_pave")
        + api.properties(
            InputProperties(
                device_type="DEVICE TYPE",
                # Should override testsharder's computed shard timeout.
                task_timeout_secs=50,
                variants=["host-asan", "asan"],
            )
        )
    )

    yield api.buildbucket_util.test("not_emu_netboot") + api.properties(
        InputProperties(
            device_type="DEVICE TYPE",
            product="products/bringup.gni",
            no_pave=True,
            variants=["host-asan", "asan"],
        )
    )

    yield api.buildbucket_util.test("aemu_ffx") + api.properties(
        InputProperties(
            device_type="AEMU",
            use_product_bundle=True,
            variants=["coverage"],
        )
    )
    yield api.buildbucket_util.test("device_ffx_test") + api.properties(
        InputProperties(
            device_type="DEVICE TYPE",
            experiments=["use_ffx_test:50", "use_ffx_strict:75"],
            variants=["coverage-rust"],
        )
    )

    yield api.buildbucket_util.test("crosvm") + api.properties(
        InputProperties(
            device_type="crosvm",
            host_device_type="GCE",
        )
    )

    yield api.buildbucket_util.test("gce_not_enabled") + api.properties(
        InputProperties(device_type="GCE", pool="fuchsia.dev.tests")
    )

    yield api.buildbucket_util.test("gce_dev") + api.properties(
        InputProperties(
            test_on_gce=True,
            device_type="GCE",
            pool="fuchsia.dev.tests",
        )
    )

    yield api.buildbucket_util.test("use_tcg_enabled") + api.properties(
        InputProperties(target_arch="riscv64", use_tcg=True)
    )

    sample_public_commit_message = """[roll] Roll fuchsia [test] This is a test commit

Sample public Commit

Original-Reviewed-on: https://fuchsia-review.googlesource.com/c/fuchsia/+/123456
Original-Revision: bbbb51a61bc81e41ce261661dab20ed032c81fc
GitOrigin-RevId: aaaac79496eb20fdf52d250437fda791562754ff
Change-Id: I1c8bba9e37aac395db3c83988ec27d8567ab5c89
"""
    yield (
        api.buildbucket_util.test(
            "try_job_commit_id_public",
            tryjob=True,
        )
        + api.properties(
            InputProperties(remote="https://fuchsia.googlesource.com/integration")
        )
        + api.git.get_commit_message(
            "shard NAME.get commit msg", sample_public_commit_message
        )
    )

    yield (
        api.buildbucket_util.test("ci_commit_id_smart_integration", tryjob=False)
        + api.properties(
            InputProperties(remote="sso://turquoise-internal/smart-integration")
        )
        + api.git.get_commit_message(
            "shard NAME.get commit msg", sample_public_commit_message
        )
    )

    yield (
        api.buildbucket_util.test("perf_publish_parameters", tryjob=False)
        + api.properties(
            InputProperties(
                catapult_dashboard_master="example.fuchsia.global.ci",
                catapult_dashboard_bot="example-core.x64-nuc",
                perf_publish_multi_device_builder=True,
                is_perf=True,
            )
        )
    )
