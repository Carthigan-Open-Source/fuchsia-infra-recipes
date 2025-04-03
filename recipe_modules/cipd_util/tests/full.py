# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cipd_util",
    "recipe_engine/assertions",
    "recipe_engine/cipd",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/step",
]
PROPERTIES = {
    "fail_if_exists": Property(
        kind=bool,
        help="Whether to fail on existing packages.",
        default=False,
    ),
    "test_is_service_account": Property(
        kind=str,
        default=None,
        help="Which uploader check test case to run: 'true', 'false', or 'error'.",
    ),
}


def RunSteps(api, fail_if_exists=False, test_is_service_account=None):
    if not test_is_service_account:
        assert api.cipd_util.platform_name == "linux-amd64"
        source_dir = api.path.start_dir
        upload_paths = [
            source_dir,
            source_dir / "my_file",
        ]
        api.cipd_util.upload_package(
            "fuchsia/foo/${platform}",
            source_dir,
            pkg_paths=upload_paths,
            search_tag={"git_revision": "abc1234", "rust_revision": "1" * 40},
            repository="https://fuchsia.googlesource.com/tools",
            metadata=[("version", "abc1234"), api.cipd.Metadata("extra_tag", "value")],
            fail_if_exists=fail_if_exists,
            tags={"key": "value"},
        )
        api.cipd_util.hardlink_tree(source_dir)

    pkg_name = "fuchsia/test/package"

    if test_is_service_account == "true":
        # A bot uploads; check_uploaded_by_service_account is expected to return successfully.
        api.cipd_util.check_uploaded_by_service_account([pkg_name], "version_sa")

    elif test_is_service_account == "false":
        # A user uploads; check_uploaded_by_service_account is expected to raise an exception.
        with api.assertions.assertRaises(api.step.StepFailure):
            api.cipd_util.check_uploaded_by_service_account([pkg_name], "version_user")

    elif test_is_service_account == "error":
        # This call is expected to fail as per GenTests' check on status="INFRA_FAILURE"
        api.cipd_util.check_uploaded_by_service_account([pkg_name], "version_error")

    elif test_is_service_account == "ignore":
        # A human uploads to an ignored path; check_uploaded_by_service_account is expected to return successfully.
        api.cipd_util.check_uploaded_by_service_account(
            ["fuchsia/infra/roller-tests/package"],
            "version_user",
        )


def GenTests(api):
    pkg = "fuchsia/foo/${platform}"
    revision_git = "abc1234"
    revision_rust = "1" * 40

    yield (
        api.buildbucket_util.test("basic")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
    )

    yield api.buildbucket_util.test("tryjob", tryjob=True)

    yield (
        api.buildbucket_util.test("existing_package")
        + api.step_data(
            f"cipd.cipd search {pkg} git_revision:{revision_git}",
            api.cipd.example_search(pkg),
        )
    )

    yield (
        api.buildbucket_util.test(
            "existing_package_with_fail_if_exists", status="FAILURE"
        )
        + api.step_data(
            f"cipd.cipd search {pkg} git_revision:{revision_git}",
            api.cipd.example_search(pkg),
        )
        + api.properties(
            fail_if_exists=True,
        )
    )

    yield (
        api.buildbucket_util.test(
            "existing_package_with_fail_if_exists_rust", status="FAILURE"
        )
        + api.step_data(
            f"cipd.cipd search {pkg} rust_revision:{revision_rust}",
            api.cipd.example_search(pkg),
        )
        + api.properties(
            fail_if_exists=True,
        )
    )

    # Tests for is_uploaded_by_service_account
    pkg_name = "fuchsia/test/package"
    yield (
        api.buildbucket_util.test("is_service_account_true")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.override_step_data(
            f"check package uploaders.cipd describe {pkg_name}",
            api.cipd.example_describe(
                pkg_name,
                user="user:service@account.gserviceaccount.com",
            ),
        )
        + api.properties(
            test_is_service_account="true",
        )
    )

    yield (
        api.buildbucket_util.test("is_service_account_false")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.override_step_data(
            f"check package uploaders.cipd describe {pkg_name}",
            api.cipd.example_describe(
                pkg_name,
                user="user:user@example.com",
            ),
        )
        + api.properties(
            test_is_service_account="false",
        )
    )

    yield (
        api.buildbucket_util.test(
            "is_service_account_describe_failure", status="INFRA_FAILURE"
        )
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.override_step_data(
            f"check package uploaders.cipd describe {pkg_name}",
            api.cipd.example_describe(
                pkg_name,
                user="user:user@example.com",
            ),
            retcode=1,
        )
        + api.properties(
            test_is_service_account="error",
        )
    )

    yield (
        api.buildbucket_util.test("is_service_account_ignored")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(test_is_service_account="ignore")
    )
