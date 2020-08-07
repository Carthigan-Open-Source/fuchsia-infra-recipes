# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.post_process import StatusSuccess
from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/kythe",
    "fuchsia/status_check",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/properties",
]

PROPERTIES = {
    "dry_run": Property(kind=bool, default=False),
}


def RunSteps(api, dry_run):
    # Not really part of dry_run, but api.kythe.kythe_dir needs to be both set
    # and not set for coverage to be complete, and this was easy.
    if dry_run:
        api.kythe.kythe_dir = api.path["start_dir"].join("kythe")
        api.kythe.kythe_libs_dir = api.path["start_dir"].join("linux-amd64")

    api.kythe.extract_and_upload(
        checkout_dir=api.path["start_dir"].join("checkout"),
        build_dir=api.path["start_dir"].join("build"),
        corpus="corpus",
        gcs_bucket="bucket",
        gcs_filename="filename",
    )


def GenTests(api):
    yield api.status_check.test("dry_run") + api.properties(dry_run=True)

    yield (
        api.status_check.test("kzips")
        + api.step_data("glob kzips",
                        api.file.glob_paths(["foo.kzip", "bar.kzip"]))
    )
