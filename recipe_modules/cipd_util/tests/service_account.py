# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cipd_util",
    "recipe_engine/assertions",
    "recipe_engine/cipd",
    "recipe_engine/platform",
    "recipe_engine/properties",
    "recipe_engine/step",
]
PROPERTIES = {
    "test_is_service_account": Property(
        kind=str,
        default=None,
        help="Which uploader check test case to run: 'true', 'false', or 'error'.",
    ),
    "test_is_authorized_sa": Property(
        kind=bool,
        default=False,
        help="Whether the package is uploaded by an authorized service account.",
    ),
    "test_prefix_found": Property(
        kind=bool,
        default=False,
        help="Whether the package prefix is found in _PKG_ENTITY_MAP.",
    ),
}


def RunSteps(
    api,
    test_is_service_account=None,
    test_is_authorized_sa=False,
    test_prefix_found=False,
):
    pkg_name = "fuchsia/test/package"
    authorized_uploader = "service@fuchsia-infra.iam.gserviceaccount.com"
    if test_is_service_account == "true":
        if test_prefix_found:
            pkg_name = "fuchsia/third_party/starnix/linux-arm64"
            if test_is_authorized_sa:
                # A bot uploads and has an authorized uploader; check_uploader is
                # expected to return successfully.
                api.cipd_util.check_uploader(
                    [pkg_name], "version_sa_authorized", [authorized_uploader]
                )
            else:
                with api.assertions.assertRaises(api.step.StepFailure):
                    # A bot uploads but it is not the authorized uploader;i
                    # check_uploader is expected to fail.
                    api.cipd_util.check_uploader(
                        [pkg_name], "version_sa_not_authorized", [authorized_uploader]
                    )
        else:
            # A bot uploads and pkg has no uploaders specified. Return successfully.
            api.cipd_util.check_uploader(["/test/pk"], "version_sa_no_prefix")

    elif test_is_service_account == "false":
        # A user uploads and pkg does not have a specified uploader; check_uploader is
        # expected to raise an exception.
        with api.assertions.assertRaises(api.step.StepFailure):
            api.cipd_util.check_uploader([pkg_name], "version_user")

    elif test_is_service_account == "error":
        # This call is expected to fail as per GenTests' check status="INFRA_FAILURE"
        api.cipd_util.check_uploader([pkg_name], "version_error", [authorized_uploader])

    elif test_is_service_account == "ignore":
        # A human uploads to an ignored path; check_uploader to return successfully.
        api.cipd_util.check_uploader(
            ["fuchsia/infra/roller-tests/package"],
            "version_user",
            [authorized_uploader],
        )


def GenTests(api):
    # Tests for check_uploader
    yield (
        api.buildbucket_util.test("is_service_account_true_authorized")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.override_step_data(
            "check package uploader.cipd describe fuchsia/third_party/starnix/linux-arm64",
            api.cipd.example_describe(
                "fuchsia/third_party/starnix/linux-arm64",
                user="user:service@fuchsia-infra.iam.gserviceaccount.com",
            ),
        )
        + api.properties(
            test_is_service_account="true",
            test_prefix_found=True,
            test_is_authorized_sa=True,
        )
    )

    yield (
        api.buildbucket_util.test("is_service_account_true_not_authorized")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.override_step_data(
            "check package uploader.cipd describe fuchsia/third_party/starnix/linux-arm64",
            api.cipd.example_describe(
                "fuchsia/third_party/starnix/linux-arm64",
                user="user:service@account.gserviceaccount.com",
            ),
        )
        + api.properties(
            test_is_service_account="true",
            test_prefix_found=True,
            test_is_authorized_sa=False,
        )
    )

    yield (
        api.buildbucket_util.test("is_service_account_true_not_found")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.properties(
            test_is_service_account="true",
            test_prefix_found=False,
        )
    )

    pkg_name = "fuchsia/test/package"
    yield (
        api.buildbucket_util.test("is_service_account_false")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.override_step_data(
            f"check package uploader.cipd describe {pkg_name}",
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
            f"check package uploader.cipd describe {pkg_name}",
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
