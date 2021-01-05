# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.post_process import StatusSuccess
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/kythe",
    "fuchsia/status_check",
    "recipe_engine/buildbucket",
    "recipe_engine/file",
    "recipe_engine/json",
    "recipe_engine/path",
]


def RunSteps(api):
    # api.kythe.kythe_dir needs to be both set and not set for coverage to be
    # complete, and this was easy.
    if api.buildbucket_util.is_tryjob:
        api.kythe.kythe_dir = api.path["start_dir"].join("kythe")
        api.kythe.kythe_libs_dir = api.path["start_dir"].join("kythe-libs")

    api.kythe.extract_and_upload(
        checkout_dir=api.path["start_dir"].join("checkout"),
        build_dir=api.path["start_dir"].join("build"),
        corpus="corpus",
        gcs_bucket="bucket",
        gcs_filename="filename",
    )


def GenTests(api):
    yield (
        api.status_check.test("try")
        + api.buildbucket.try_build()
        + api.step_data("validate kzip", stdout=api.json.output({}))
    )

    yield (
        api.status_check.test("kzips")
        + api.step_data("glob kzips", api.file.glob_paths(["foo.kzip", "bar.kzip"]))
        + api.step_data("validate kzip", stdout=api.json.output({}))
    )

    yield api.status_check.test("validation_no_output", status="failure")

    yield (
        api.status_check.test("validation_failure", status="failure")
        + api.step_data(
            "validate kzip", stdout=api.json.output({"critical_kzip_errors": ["error"]})
        )
    )
