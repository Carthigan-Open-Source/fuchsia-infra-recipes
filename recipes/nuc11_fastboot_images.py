# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for uploading nuc11 images to CIPD paths
fuchsia_internal/infra/images/nuc11/gpt.bin and
fuchsia_internal/infra/images/nuc11/bootx64_glb.efi.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.nuc11_fastboot_images import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    checkout as checkout_module,
    cipd_util as cipd_util_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    file as file_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    checkout: checkout_module.API
    cipd_util: cipd_util_module.API
    file: file_module.API
    raw_result: raw_result_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    file: file_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    build_results = api.build.with_options(
        checkout=checkout, fint_params_path=props.fint_params_path
    )
    assert build_results is not None

    fastboot_images_path = build_results.build_dir.joinpath(
        "nuc11_fastboot_images_location.json"
    )
    paths_json = api.file.read_json(
        "read fastboot images paths json", fastboot_images_path
    )

    gpt_bin_path = build_results.build_dir / paths_json["gpt_bin_path"]
    fastboot_tcp_gbl_path = (
        build_results.build_dir / paths_json["fastboot_tcp_gbl_path"]
    )
    # Upload gpt.bin to cipd
    api.cipd_util.upload_package(
        "fuchsia_internal/infra/images/nuc11/gpt.bin",
        gpt_bin_path.parent,
        search_tag={"git_revision": checkout.integration_base_revision},
        repository=props.remote,
        name="gpt.bin",
    )

    # Upload bootx64_glb.efi to cipd
    api.cipd_util.upload_package(
        "fuchsia_internal/infra/images/nuc11/bootx64_glb.efi",
        fastboot_tcp_gbl_path.parent,
        pkg_paths=[fastboot_tcp_gbl_path],
        search_tag={"git_revision": checkout.integration_base_revision},
        repository=props.remote,
        name="bootx64_glb.efi",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.properties(
            InputProperties(
                remote="https://fuchsia.googlesource.com/fuchsia",
                manifest="minimal",
                fint_params_path="specs/nuc11-images.textproto",
            )
        )
        + api.step_data(
            "read fastboot images paths json",
            api.file.read_json(
                {
                    "gpt_bin_path": "src/firmware/gigaboot/boards/nuc/gpt.bin",
                    "fastboot_tcp_gbl_path": "prebuilt/images/bootx64_gbl.efi",
                }
            ),
        )
    )
