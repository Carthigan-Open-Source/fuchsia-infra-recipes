# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for uploading build and test outputs."""

DEPS = [
    "fuchsia/status_check",
    "fuchsia/upload",
    "recipe_engine/buildbucket",
    "recipe_engine/path",
    "recipe_engine/properties",
]

from recipe_engine.recipe_api import Property

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

PROPERTIES = {
    "parent_build_id": Property(
        kind=int,
        help="Buildbucket ID of this build's parent build",
        default=None,
    ),
    "rsync": Property(
        kind=bool,
        help="Whether to use rsync rather than cp for uploading directories to GCS",
        default=True,
    ),
}


def RunSteps(api, parent_build_id, rsync):
    gcs_bucket = "bucket"
    file_path = api.path["cleanup"].join("file-to-upload.txt")
    api.upload.file_to_gcs(
        source=file_path,
        bucket=gcs_bucket,
        subpath="dest",
        namespace=parent_build_id,
    )

    dir_path = api.path["cleanup"].join("dir-to-upload")
    api.upload.directory_to_gcs(
        source=dir_path,
        bucket=gcs_bucket,
        subpath="dest",
        namespace=parent_build_id,
        rsync=rsync,
    )


def GenTests(api):
    yield api.status_check.test("basic") + api.buildbucket.ci_build()
    yield (
        api.status_check.test("led_job")
        + api.properties(
            rsync=False,
            **{"$recipe_engine/led": {"led_run_id": "led/user_example.com/abc123"}}
        )
    )
    yield api.status_check.test("child_build") + api.properties(parent_build_id=1234)
