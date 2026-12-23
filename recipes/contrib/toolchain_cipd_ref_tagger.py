# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for updating CIPD refs based on the output properties of dryrun rollers"""

from __future__ import annotations

import datetime
import enum
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import (
    build as build_pb2,
    common as common_pb2,
)
from PB.recipe_engine import result as result_pb2
from PB.recipes.fuchsia.contrib.toolchain_cipd_ref_tagger import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    cipd as cipd_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket_util: buildbucket_util_module.API
    cipd: cipd_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API
    cipd: cipd_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties
_SECONDS_PER_DAY = 24 * 3600

RUST_OUTPUT_PROPERTY = "candidate_rust_version"
LLVM_OUTPUT_PROPERTY = "candidate_llvm_version"


@wrap_run_steps
def RunSteps(
    api: DEPS,
    props: InputProperties,
) -> result_pb2.RawResult | None:
    refs = props.refs or ["nightly"]

    recent_builds = api.buildbucket_util.last_n_builds(
        bucket=props.roller_bucket,
        builder=props.roller_name,
        max_age=datetime.timedelta(days=21),
        n=20,
    )

    api.step.empty(f"Test {len(recent_builds)}")
    statuses = {SetStatus.NEWLY_SET: 0, SetStatus.ALREADY_SET: 0}
    for build in recent_builds:
        if (
            build.output.properties
            and props.output_property_name in build.output.properties
        ):
            candidate_tag = build.output.properties[props.output_property_name]
            assert isinstance(candidate_tag, str)
            for package in props.packages:
                for ref in refs:
                    result = set_ref(
                        api=api,
                        name=package,
                        version=candidate_tag,
                        ref=ref,
                        dry_run=props.dry_run,
                    )
                    statuses[result] += 1
            break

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
    version = "git_revision:521080386e13f6708dff74e80008aa276ee3cde9"
    # roller_name="clang-rust-toolchain-latest-roller-dryrun"
    roller_name = "dryrunroller"
    roller_bucket = "prod"
    output_property_name = "candidate_llvm_version"
    packages = [
        "fuchsia/third_party/clang/linux-amd64",
        "fuchsia/third_party/clang/linux-arm64",
        "fuchsia/third_party/clang/mac-amd64",
    ]
    refs = [
        "nightly",
    ]

    def gen_build_message(
        api: TEST_DEPS,
        id_offset: int,
        builder: str,
        revision: str,
        bucket: str = roller_bucket,
        status: str = "SUCCESS",
    ) -> build_pb2.Build:
        build_res = api.buildbucket.ci_build_message(
            build_id=8945511751514863184 + id_offset,
            project="fuchsia",
            bucket=bucket,
            builder=builder,
            revision=revision,
            status=status,
        )
        build_res.output.properties[output_property_name] = version
        return build_res

    default_mock_search_data = api.buildbucket.simulated_search_results(
        step_name="buildbucket.search",
        builds=[
            gen_build_message(api, 0, roller_name, "1" * 40),
            gen_build_message(api, 1, roller_name, "2" * 40),
        ],
    )

    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "roller_name": roller_name,
            "roller_bucket": roller_bucket,
            "output_property_name": output_property_name,
            "packages": packages,
            "refs": refs,
            "dry_run": False,
        }
        props.update(kwargs)
        return api.properties(InputProperties(**props))

    def cipd_describe(package: str, ref: str) -> recipe_test_api.TestData:
        return api.step_data(
            f"{package}.cipd describe {package}",
            api.cipd.example_describe(
                package,
                version,
                test_data_refs=(ref,),
            ),
        )

    default_mock_cipd_data = cipd_describe(
        "fuchsia/third_party/clang/linux-amd64", "nightly"
    )

    yield (api.test("default") + properties() + default_mock_search_data)

    yield (
        api.test("default_dry_run")
        + properties(dry_run=True)
        + default_mock_search_data
    )

    yield (
        api.test("default_already_set")
        + properties(dry_run=True)
        + default_mock_search_data
        + default_mock_cipd_data
    )
