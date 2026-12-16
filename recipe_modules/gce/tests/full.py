# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.go.chromium.org.luci.buildbucket.proto import build as build_pb2

from RECIPE_MODULES.fuchsia import gce as gce_module
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    path as path_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gce: gce_module.API
    path: path_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API


def RunSteps(api: DEPS) -> None:
    product_bundles = [
        {
            "name": "unbuilt.x64",
            "path": "obj/products/unbuilt/product_bundle.x64",
            "uefi_disk_path": "obj/products/unbuilt/product_bundle.x64/disk.raw",
        },
        {
            "name": "core.x64",
            "path": "obj/products/core/product_bundle.x64",
        },
    ]
    assert (
        api.gce.uefi_disk_destination(api.path.start_dir, product_bundles, "123456789")
        is None
    )
    api.gce.prepare_uefi_disk(
        api.path.start_dir / "host_x64/make-fuchsia-vol",
        api.path.start_dir,
        product_bundles,
        "core.x64",
        "x64",
    )
    api.gce.prepare_uefi_disk(
        api.path.start_dir / "host_x64/make-fuchsia-vol",
        api.path.start_dir,
        product_bundles,
        "fuchsia.x64",
        "x64",
    )
    assert (
        api.gce.uefi_disk_destination(api.path.start_dir, product_bundles, "123456789")
        == "builds/123456789/product_bundles/core.x64/disk.tar.gz"
    )
    api.gce.create_image(
        "http://gce-endpoint",
        "cloud-project",
        api.path.start_dir,
        product_bundles,
        "50a0cbcff444d810",
        "fuchsia-artifacts",
        "123456789",
        arch="x64",
    )

    output_path = api.path.mkdtemp() / "gce.json"
    api.gce.create_botanist_config(
        "http://gce-endpoint",
        "cloud-project",
        "n2-standard-4",
        "50a0cbcff444d810",
        output_path,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.buildbucket.build(
            build_pb2.Build(
                infra=build_pb2.BuildInfra(
                    backend=build_pb2.BuildInfra.Backend(
                        hostname="chrome-swarming.appspot.com",
                    )
                )
            )
        )
    )
