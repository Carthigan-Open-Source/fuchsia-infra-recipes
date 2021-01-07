# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can
# found in the LICENSE file.

DEPS = [
    "fuchsia/artifacts",
    "fuchsia/build",
    "fuchsia/buildbucket_util",
    "fuchsia/checkout",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/path",
]


def RunSteps(api):
    checkout = api.checkout.fuchsia_with_options(
        path=api.path["start_dir"],
        manifest="minimal",
        remote="https://fuchsia.googlesource.com/manifest",
    )
    build_results = api.build.with_options(
        checkout=checkout,
        fint_params_path="specs/builder.fint.textproto",
        target="x64",
        build_type="debug",
        product="products/core.gni",
        board="boards/x64.gni",
    )

    api.artifacts.gcs_bucket = "fuchsia-artifacts"
    api.artifacts.uuid = api.buildbucket_util.id
    api.artifacts.upload("upload artifacts", build_results, True, sign_artifacts=True)
    api.artifacts.debug_symbol_url()
    api.artifacts.package_repo_url()
    api.artifacts.package_repo_url(host="127.0.0.1")
    api.artifacts.package_blob_url()
    api.artifacts.package_blob_url(host="127.0.0.1")
    api.artifacts.image_url()
    api.artifacts.image_url(host="127.0.0.1")

    api.artifacts.create_gce_image(
        True, build_results, "chrome-swarming", "50a0cbcff444d810"
    )
    api.artifacts.create_gce_image(
        False, build_results, "chrome-swarming", "50a0cbcff444d810"
    )


def GenTests(api):
    yield api.status_check.test("basic") + api.buildbucket.try_build()
