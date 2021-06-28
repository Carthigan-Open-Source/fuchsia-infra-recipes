# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/archive",
    "fuchsia/status_check",
    "fuchsia/upload",
    "recipe_engine/path",
    "recipe_engine/properties",
]


def RunSteps(api):
    dir_path = api.path["cleanup"].join("dir-to-upload")
    tree = api.archive.tree(dir_path)
    temp_file = api.path.mkstemp()
    tree.register_link(target=temp_file, linkname=tree.root.join("temp"))
    tree.create_links("create links")
    upload_paths = [
        api.upload.DirectoryPath(tree.root),
        api.upload.FilePath(tree.root.join("my_file")),
    ]
    api.archive.upload(tree.root)
    api.archive.upload(tree.root, upload_paths, output_property="isolated")
    api.archive.download("", api.path["cleanup"].join("output_dir"))


def GenTests(api):
    yield api.status_check.test("basic")

    yield api.status_check.test("use_rbe_cas") + api.properties(
        **{"experimental.rbe_cas": True}
    )
