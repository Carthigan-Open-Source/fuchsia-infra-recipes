# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for updating CIPD refs based on the contents of Fuchsia integration."""

from __future__ import annotations

import enum
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from google.protobuf import json_format

from recipe_engine import post_process, recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import common as common_pb2
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.cipd_integration_tagger import InputProperties

from RECIPE_MODULES.fuchsia import (
    checkout as checkout_module,
    jiri as jiri_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    context as context_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    checkout: checkout_module.API
    cipd: cipd_module.API
    context: context_module.API
    jiri: jiri_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    cipd: cipd_module.TEST_API
    jiri: jiri_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(
    api: DEPS,
    props: InputProperties,
) -> result_pb2.RawResult | None:
    props.ref = props.ref or "integration"

    # TODO(nmulcahey): Get the manifest structure without checkout out all of
    # Fuchsia. Jiri doesn't currently expose this as an explicit option, it
    # may be possible to do it by running int + import + using remote
    # manifests. But at least the packages and run-hooks can be skipped.
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
        fetch_packages=False,
    )

    statuses = {SetStatus.NEWLY_SET: 0, SetStatus.ALREADY_SET: 0}

    with api.context(cwd=checkout.root_dir):
        package_map = dict(props.package_map or {})
        for package in props.packages or []:
            if package not in package_map:
                package_map[package] = []
        packages = list(package_map)
        package_data = api.jiri.package(packages)

        for package in package_data:
            platforms = package.get("platforms", None)

            for related_package in package_map.get(package["name"], []):
                result = set_ref(
                    api=api,
                    name=related_package,
                    version=package["version"],
                    ref=props.ref,
                    dry_run=props.dry_run,
                )
                statuses[result] += 1

            if not platforms:
                result = set_ref(
                    api=api,
                    name=package["name"],
                    version=package["version"],
                    ref=props.ref,
                    dry_run=props.dry_run,
                )
                statuses[result] += 1
                continue

            for platform in platforms:
                result = set_ref(
                    api=api,
                    name=package["name"].replace("${platform}", platform),
                    version=package["version"],
                    ref=props.ref,
                    dry_run=props.dry_run,
                )
                statuses[result] += 1

    newly_set = (
        f"newly set refs on {statuses[SetStatus.NEWLY_SET]} "
        f"package{'' if statuses[SetStatus.NEWLY_SET] == 1 else 's'}"
    )

    already_set = (
        f"already set refs on {statuses[SetStatus.ALREADY_SET]} "
        f"package{'' if statuses[SetStatus.ALREADY_SET] == 1 else 's'}"
    )

    api.step.empty(newly_set)
    api.step.empty(already_set)

    if statuses[SetStatus.NEWLY_SET]:
        return result_pb2.RawResult(
            summary_markdown=newly_set,
            status=common_pb2.SUCCESS,
        )


class SetStatus(enum.Enum):
    ALREADY_SET = 1
    NEWLY_SET = 2


def set_ref(
    api: DEPS,
    name: str,
    version: str,
    ref: str,
    dry_run: bool,
) -> SetStatus:
    with api.step.nest(name) as pres:
        instance = api.cipd.describe(name, version)
        for entry in instance.refs:
            if entry.ref == ref:
                api.step.empty("already set")
                return SetStatus.ALREADY_SET

        if dry_run:
            with api.step.nest(f"cipd set-ref {name}"):
                api.step.empty(f"{version} {ref}")
            pres.step_summary_text = "dry-run"
        else:
            api.cipd.set_ref(
                package_name=name,
                version=version,
                refs=[ref],
            )
            pres.step_summary_text = f"set-ref {ref}"
        return SetStatus.NEWLY_SET


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    version = "0123456789ABCDEF"
    version_1 = "0123456789ABCDEF,1"
    unset_version = "DEADBEAF"

    def package_test_data() -> recipe_test_api.StepTestData:
        data = [
            {
                "name": "ref-set/${platform}",
                "platforms": ["linux-x64", "mac-x64"],
                "version": version,
            },
            {
                "name": "ref-set/linux-arm64",
                "version": version_1,
            },
            {
                "name": "ref-unset/${platform}",
                "platforms": ["linux-x64"],
                "version": unset_version,
            },
        ]
        return api.jiri.package(data)

    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "packages": ["ref-set/${platform}", "ref-unset/${platform}"],
            "remote": "https://fuchsia.googlesource.com/integration",
            "manifest": "flower",
        }
        props.update(kwargs)
        return api.properties(json_format.ParseDict(props, InputProperties()))

    def properties_with_map(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "packages": [],
            "package_map": {
                "ref-set/${platform}": [
                    "ref-set-related/linux-x64",
                ],
                "ref-unset/${platform}": [],
            },
            "remote": "https://fuchsia.googlesource.com/integration",
            "manifest": "flower",
        }
        props.update(kwargs)
        return api.properties(json_format.ParseDict(props, InputProperties()))

    def cipd_describe(package: str, ref: str) -> recipe_test_api.TestData:
        return api.step_data(
            f"{package}.cipd describe {package}",
            api.cipd.example_describe(
                package,
                version,
                test_data_refs=(ref,),
            ),
        )

    def newly_set(
        package: str,
        version: str,
        ref: str = "integration",
        dry_run: bool = False,
    ) -> recipe_test_api.TestData:
        step_name = f"{package}.cipd set-ref {package}"
        res = api.post_process(post_process.MustRun, step_name)
        if dry_run:
            res += api.post_process(
                post_process.MustRun, f"{step_name}.{version} {ref}"
            )
        else:
            res += api.post_process(
                post_process.StepCommandContains,
                step_name,
                ("-version", version),
            )
            res += api.post_process(
                post_process.StepCommandContains,
                step_name,
                ("-ref", ref),
            )
        return res

    def already_set(package: str) -> recipe_test_api.TestData:
        res = api.post_process(post_process.MustRun, package)
        res += api.post_process(
            post_process.DoesNotRun,
            f"{package}.cipd set-ref {package}",
        )
        res += api.post_process(
            post_process.MustRun,
            f"{package}.already set",
        )
        return res

    def summary(*, newly_set: int, already_set: int) -> recipe_test_api.TestData:
        res = api.post_process(
            post_process.MustRun,
            f"newly set refs on {newly_set} package{'' if newly_set == 1 else 's'}",
        )
        res += api.post_process(
            post_process.MustRun,
            f"already set refs on {already_set} "
            f"package{'' if already_set == 1 else 's'}",
        )
        return res

    yield (
        api.test("default")
        + properties()
        + api.step_data("jiri package", package_test_data())
        + newly_set("ref-set/linux-x64", version)
        + newly_set("ref-set/mac-x64", version)
        + newly_set("ref-set/linux-arm64", version_1)
        + newly_set("ref-unset/linux-x64", unset_version)
        + summary(newly_set=4, already_set=0)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("default_with_map")
        + properties_with_map()
        + api.step_data("jiri package", package_test_data())
        + newly_set("ref-set/linux-x64", version)
        + newly_set("ref-set/mac-x64", version)
        + newly_set("ref-set/linux-arm64", version_1)
        + newly_set("ref-unset/linux-x64", unset_version)
        + newly_set("ref-set-related/linux-x64", version)
        + summary(newly_set=5, already_set=0)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("dry_run")
        + properties(dry_run=True)
        + api.step_data("jiri package", package_test_data())
        + newly_set("ref-set/linux-x64", version, dry_run=True)
        + newly_set("ref-set/mac-x64", version, dry_run=True)
        + newly_set("ref-set/linux-arm64", version_1, dry_run=True)
        + newly_set("ref-unset/linux-x64", unset_version, dry_run=True)
        + summary(newly_set=4, already_set=0)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("already_set")
        + properties()
        + api.step_data("jiri package", package_test_data())
        + cipd_describe("ref-set/linux-x64", "integration")
        + already_set("ref-set/linux-x64")
        + newly_set("ref-set/mac-x64", version)
        + cipd_describe("ref-set/linux-arm64", "integration")
        + already_set("ref-set/linux-arm64")
        + newly_set("ref-unset/linux-x64", unset_version)
        + summary(newly_set=2, already_set=2)
        + api.post_process(post_process.DropExpectation)
    )
