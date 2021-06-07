# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/archive",
    "fuchsia/status_check",
    "fuchsia/upload",
    "recipe_engine/path",
]


def RunSteps(api):
    dir_path = api.path["cleanup"].join("dir-to-upload")
    upload_paths = [
        api.upload.DirectoryPath(dir_path),
        api.upload.FilePath(dir_path.join("my_file")),
    ]
    api.archive.upload(dir_path, upload_paths)
    api.archive.upload(dir_path, upload_paths, output_property="isolated")
    api.archive.download("", api.path["cleanup"].join("output_dir"))


def GenTests(api):
    yield api.status_check.test("basic")
