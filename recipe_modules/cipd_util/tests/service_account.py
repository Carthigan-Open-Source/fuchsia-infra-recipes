# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.cipd_util.tests.service_account import (
    ServiceAccountInputProperties,
)

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    cipd_util as cipd_util_module,
)
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd_util: cipd_util_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    cipd: cipd_module.TEST_API
    properties: properties_module.TEST_API


_PACKAGE = "fuchsia/test/package"

INLINE_PROPERTIES_PROTO = """
message ServiceAccountInputProperties {
    string allowed_uploader = 1;
    string package = 2;
    bool empty_packages = 3;
}
"""

PROPERTIES = ServiceAccountInputProperties

_AUTHORIZED_UPLOADER = "service@fuchsia-infra.iam.gserviceaccount.com"


def RunSteps(api: DEPS, props: ServiceAccountInputProperties) -> None:
    packages = [] if props.empty_packages else [props.package or _PACKAGE]
    api.cipd_util.check_uploader(
        packages,
        "version_sa_authorized",
        [props.allowed_uploader] if props.allowed_uploader else [],
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def props(
        *,
        allowed_uploader: str | None = _AUTHORIZED_UPLOADER,
        package: str = _PACKAGE,
        empty_packages: bool = False,
    ) -> recipe_test_api.TestData:
        return api.properties(
            ServiceAccountInputProperties(
                allowed_uploader=allowed_uploader,
                package=package,
                empty_packages=empty_packages,
            )
        )

    def describe_step_name(package: str = _PACKAGE) -> str:
        return f"check package uploader.{package}.cipd describe {package}"

    def cipd_describe(
        user: str, package: str = _PACKAGE, retcode: int = 0
    ) -> recipe_test_api.TestData:
        return api.override_step_data(
            describe_step_name(package),
            api.cipd.example_describe(package, user=f"user:{user}"),
            retcode=retcode,
        )

    def must_run(package: str, step_name: str) -> recipe_test_api.TestData:
        return api.post_process(
            post_process.MustRun,
            f"check package uploader.{package}.{step_name}",
        )

    yield (
        api.buildbucket_util.test("authorized_service_account")
        + props()
        + cipd_describe(_AUTHORIZED_UPLOADER)
        + must_run(_PACKAGE, "uploaded by allowlisted service account")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "service_account_not_authorized",
            status="FAILURE",
        )
        + props()
        + cipd_describe("service@account.gserviceaccount.com")
        + must_run(_PACKAGE, "not uploaded by allowlisted service account")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("allowlist_empty_robot")
        + props(allowed_uploader=None)
        + cipd_describe("service@account.gserviceaccount.com")
        + must_run(_PACKAGE, "allowlist empty")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("allowlist_empty_human", status="FAILURE")
        + props(allowed_uploader=None)
        + cipd_describe("user@example.com")
        + must_run(_PACKAGE, "allowlist empty")
        + must_run(_PACKAGE, "uploader not a service account")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("non_service_account", status="FAILURE")
        + props()
        + cipd_describe("user@example.com")
        + must_run(_PACKAGE, "not uploaded by allowlisted service account")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("describe_failure", status="INFRA_FAILURE")
        + cipd_describe("user@example.com", retcode=1)
        + api.post_process(post_process.DropExpectation)
    )

    roller_test_package = "fuchsia/infra/roller-tests/foo"
    yield (
        api.buildbucket_util.test("ignored_path")
        + props(package=roller_test_package)
        + api.post_process(
            post_process.DoesNotRun,
            describe_step_name(roller_test_package),
        )
        + must_run(roller_test_package, "ignoring")
        + api.post_process(post_process.DropExpectation)
    )

    unexpanded_package = f"{_PACKAGE}/${{platform}}"
    yield (
        api.buildbucket_util.test("unexpanded_template", status="FAILURE")
        + props(package=unexpanded_package)
        + api.post_process(
            post_process.DoesNotRun,
            describe_step_name(unexpanded_package),
        )
        + must_run(unexpanded_package, "unexpanded package template")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("empty_packages", status="FAILURE")
        + props(empty_packages=True)
        + api.post_process(
            post_process.MustRun,
            "check package uploader.no packages to check",
        )
        + api.post_process(post_process.DropExpectation)
    )
