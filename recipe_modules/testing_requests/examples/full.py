# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.infra.fuchsia import Fuchsia
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/artifacts",
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/testing",
    "fuchsia/testing_requests",
    "fuchsia/testsharder",
    "recipe_engine/buildbucket",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = {
    "build_artifact_hash": Property(
        kind=str, help="Hash for which build artifact may be downloaded", default="abc"
    ),
    "device_type": Property(
        kind=str,
        help="Passed through to spec field Fuchsia.Test.device_type",
        default="QEMU",
    ),
    "pave": Property(
        kind=bool, help="Passed through to spec field Fuchsia.Test.pave", default=True
    ),
    "target_cpu": Property(kind=str, help="target CPU for build", default="arm64"),
    "test_in_shards": Property(
        kind=bool,
        help="Passed through to spec field Fuchsia.Test.test_in_shards",
        default=False,
    ),
    "deprecated": Property(
        kind=bool, help="Whether to use the deprecated code path", default=False
    ),
    "per_test_timeout_secs": Property(
        kind=int,
        help="Passed through to spec field Fuchsia.Test.per_test_timeout_secs",
        default=0,
    ),
    "use_runtests": Property(kind=bool, help="Whether to use runtests", default=False),
    "variants": Property(kind=list, help="GN variants", default=[]),
    "zircon_args": Property(
        kind=list, help="kernel command-line arguments", default=[]
    ),
}


def RunSteps(
    api,
    device_type,
    pave,
    target_cpu,
    test_in_shards,
    deprecated,
    per_test_timeout_secs,
    use_runtests,
    variants,
    zircon_args,
):
    unit_tests(api)

    # Intended to be a minimal amount of code to create a valid FuchsiaBuildResults object.
    checkout_root = api.path["start_dir"]
    checkout = api.checkout.CheckoutResults(
        checkout_root,
        snapshot_file=api.path["start_dir"].join("snapshot"),
        release_version=None,
        source_manifest={},
    )
    fuchsia_build_dir = checkout_root.join("out", "default")
    gn_results = api.build.gn_results(fuchsia_build_dir)
    images_list = api.json.read(
        "read images", fuchsia_build_dir.join("images.json")
    ).json.output
    images_dict = {i["type"] + "/" + i["name"]: i for i in images_list}
    build_results = api.build.build_results(
        checkout,
        target_cpu,
        variants,
        "build-type",
        fuchsia_build_dir,
        checkout_root.join("out", "default.zircon"),
        "//boards/foo.gni",
        "//products/foo.gni",
        gn_results,
        images_dict,
    )

    # Configure context of uploaded artifacts for test task construction.
    api.artifacts.gcs_bucket = "fuchsia-artifacts"
    api.artifacts.uuid = api.buildbucket_util.id

    test_spec = Fuchsia.Test(
        device_type=device_type,
        pave=pave,
        pool="fuchsia.tests",
        test_in_shards=test_in_shards,
        per_test_timeout_secs=per_test_timeout_secs,
        use_runtests=use_runtests,
        default_service_account="default_service_account",
        targets_serial=True,
        zircon_args=zircon_args,
    )

    if deprecated:
        task_requests = api.testing_requests.deprecated_task_requests(
            build_results,
            api.buildbucket.build,
            api.testing_requests.deprecated_test_cmds(test_spec),
            test_spec.device_type,
            test_spec.pool,
            test_spec.timeout_secs,
            test_spec.pave,
            default_service_account=test_spec.default_service_account,
            zircon_args=test_spec.zircon_args,
        )
        assert len(task_requests) == 1
    else:
        shards = (
            api.testsharder.Shard(
                "NAME",
                tests=[
                    api.testsharder.Test(
                        name="TEST",
                        label="//path/to/test:test(//toolchain)",
                        os="linux",
                        path="/path/to/test",
                    )
                ],
                deps=["path/to/a/dep"],
                dimensions={"device_type": device_type},
                netboot=not pave,
                service_account="foo@bar.com",
            ),
        )
        task_requests = api.testing_requests.task_requests(
            build_results,
            api.buildbucket.build,
            test_spec.per_test_timeout_secs,
            test_spec.pool,
            shards,
            test_spec.swarming_expiration_timeout_secs,
            test_spec.swarming_io_timeout_secs,
            test_spec.use_runtests,
            test_spec.timeout_secs,
            test_spec.default_service_account,
            test_spec.pave,
            test_spec.targets_serial,
            release_version="0.20200531.0.1",
            zircon_args=test_spec.zircon_args,
        )

    task_requests_data = [r.to_jsonish() for r in task_requests]
    step = api.step("task requests", None)
    step.presentation.step_text = str(task_requests_data)


def assert_raises(expected_exception, func):
    try:
        func()
    except expected_exception:
        pass
    else:
        raise AssertionError("Expected exception was not raised")


def unit_tests(api):
    assert api.testing_requests.get_catapult_dashboard_env_vars(
        "example.fuchsia.global.ci", "example-fuchsia-x64-nuc", "refs/heads/master"
    ) == {
        "CATAPULT_DASHBOARD_MASTER": "example.fuchsia.global.ci",
        "CATAPULT_DASHBOARD_BOT": "example-fuchsia-x64-nuc",
    }

    assert api.testing_requests.get_catapult_dashboard_env_vars(
        "example.fuchsia.global.ci",
        "example-fuchsia-x64-nuc",
        "refs/heads/releases/releasefoo",
    ) == {
        "CATAPULT_DASHBOARD_MASTER": "example.fuchsia.global.ci.releasefoo",
        "CATAPULT_DASHBOARD_BOT": "example-fuchsia-x64-nuc",
    }

    assert (
        api.testing_requests.get_catapult_dashboard_env_vars(
            "example.fuchsia.global.ci",
            "example-fuchsia-x64-nuc",
            "refs/heads/otherbranch",
        )
        == {}
    )

    # If Catapult upload names are not specified in the infra spec, the env
    # vars should not get set.
    assert (
        api.testing_requests.get_catapult_dashboard_env_vars(
            "", "", "refs/heads/master"
        )
        == {}
    )
    assert (
        api.testing_requests.get_catapult_dashboard_env_vars(
            "", "", "refs/heads/releases/releasefoo"
        )
        == {}
    )
    assert (
        api.testing_requests.get_catapult_dashboard_env_vars(
            "", "", "refs/heads/otherbranch"
        )
        == {}
    )

    # Test that the function raises an exception if only one of the two
    # parameters is provided.
    assert_raises(
        ValueError,
        lambda: api.testing_requests.get_catapult_dashboard_env_vars(
            "global.ci", "", "refs/heads/master"
        ),
    )
    assert_raises(
        ValueError,
        lambda: api.testing_requests.get_catapult_dashboard_env_vars(
            "", "fuchsia-x64-nuc", "refs/heads/master"
        ),
    )

    # Test assert_raises() to fulfill code coverage requirements.
    assert_raises(AssertionError, lambda: assert_raises(ValueError, lambda: None))


def GenTests(api):
    # For coverage
    api.testing_requests.task_requests_step_data(
        [api.testing_requests.task_request_jsonish(False)], ""
    )
    api.testing_requests.default_tests()

    def test(name):
        return api.test(name) + api.step_data(
            "read images", api.build.mock_image_manifest()
        )

    # Test cases for running Fuchsia tests as a swarming task.
    yield test("deprecated_qemu") + api.properties(
        deprecated=True,
        device_type="QEMU",
        per_test_timeout_secs=1,
        test_in_shards=False,
        variants=["host-asan", "asan"],
        zircon_args=["zircon_arg=true", "zircon_arg2=true"],
    )
    yield test("deprecated_aemu") + api.properties(
        deprecated=True,
        device_type="AEMU",
        per_test_timeout_secs=1,
        test_in_shards=False,
        variants=["host-asan", "asan"],
    )

    yield test("deprecated_non_emu_pave") + api.properties(
        deprecated=True,
        pave=True,
        device_type="DEVICE TYPE",
        test_in_shards=False,
        variants=["host-asan", "asan"],
        zircon_args=["zircon_arg=true", "zircon_arg2=true"],
    )
    yield test("deprecated_non_emu_netboot") + api.properties(
        deprecated=True, pave=False, device_type="DEVICE TYPE", test_in_shards=False,
    )

    yield test("not_emu_pave") + api.properties(
        device_type="DEVICE TYPE",
        use_runtests=True,
        per_test_timeout_secs=1,
        variants=["host-asan", "asan"],
        zircon_args=["zircon_arg=true", "zircon_arg2=true"],
    )

    yield test("not_emu_netboot") + api.properties(
        device_type="DEVICE TYPE",
        pave=False,
        use_runtests=True,
        per_test_timeout_secs=1,
        variants=["host-asan", "asan"],
    )

    yield test("qemu") + api.properties(
        target_cpu="x64",
        per_test_timeout_secs=1,
        zircon_args=["zircon_arg=true", "zircon_arg2=true"],
    )

    yield test("qemu_variants") + api.properties(
        per_test_timeout_secs=1,
        zircon_args=["zircon_arg=true", "zircon_arg2=true"],
        variants=["host-asan", "asan"],
    )

    yield test("aemu") + api.properties(device_type="AEMU",)
