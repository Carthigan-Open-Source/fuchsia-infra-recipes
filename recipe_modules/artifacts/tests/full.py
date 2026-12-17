# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    artifacts as artifacts_module,
    build as build_module,
    checkout as checkout_module,
)
from RECIPE_MODULES.fuchsia.artifacts.api import TRANSIENT_ERROR_RETCODE
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    json as json_module,
    path as path_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    artifacts: artifacts_module.API
    build: build_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    json: json_module.API
    path: path_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket: buildbucket_module.TEST_API


UPLOAD_TIMEOUT = 30 * 60


def RunSteps(api: DEPS) -> None:
    checkout = api.checkout.fuchsia_with_options(
        manifest="minimal",
        remote="https://fuchsia.googlesource.com/manifest",
    )
    api.build.with_options(
        checkout=checkout,
        fint_params_path="fint_params/builder.textproto",
    )

    upload_manifest = api.json.input(
        [
            {"source": "a.txt", "destination": "a.txt"},
            {"source": "blob", "destination": "blobs/1/blob"},
        ]
    )
    api.artifacts.verify_blobs(
        "verify blobs",
        upload_manifest,
    )
    api.artifacts.gcs_bucket = "fuchsia-artifacts"
    api.artifacts.namespace = str(api.buildbucket.build.id)
    api.artifacts.upload(
        "upload artifacts",
        upload_manifest,
        sign_artifacts=True,
        timeout_secs=UPLOAD_TIMEOUT,
    )
    api.artifacts.report_provenance("report provenance", upload_manifest)
    api.artifacts.download("download artifact", "src", api.path.start_dir / "dest")
    api.artifacts.debug_symbol_url()
    api.artifacts.debuginfod_url()
    api.artifacts.package_repo_url()
    api.artifacts.package_repo_url(host="127.0.0.1")
    api.artifacts.package_blob_url()
    api.artifacts.package_blob_url(host="127.0.0.1")
    api.artifacts.image_url()
    api.artifacts.image_url(host="127.0.0.1")
    api.artifacts.assembly_manifest_url()


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.buildbucket.try_build()
        + api.post_process(post_process.PropertyEquals, "upload_provenance_ok", True)
    )
    yield (
        api.test("transient_failure", status="INFRA_FAILURE")
        + api.step_data("upload artifacts", retcode=TRANSIENT_ERROR_RETCODE)
    )
    yield (
        api.test("non_transient_failure", status="FAILURE")
        + api.step_data("upload artifacts", retcode=1)
    )
    yield (
        api.test("build_cancelled", status="INFRA_FAILURE")
        + api.step_data("upload artifacts", cancel=True)
        + api.post_process(post_process.StepCanceled, "upload artifacts")
    )
    yield (
        api.test("timeout", status="INFRA_FAILURE")
        + api.step_data("upload artifacts", times_out_after=UPLOAD_TIMEOUT + 1)
    )
    yield (
        api.test("report_provenance_failure")
        + api.step_data("report provenance", retcode=1)
        + api.post_process(post_process.StepWarning, "report provenance")
        + api.post_process(post_process.PropertyEquals, "upload_provenance_ok", False)
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )
    yield (
        api.test("report_provenance_cancelled", status="INFRA_FAILURE")
        + api.step_data("report provenance", cancel=True)
        + api.post_process(post_process.StepCanceled, "report provenance")
        + api.post_process(post_process.DropExpectation)
    )
