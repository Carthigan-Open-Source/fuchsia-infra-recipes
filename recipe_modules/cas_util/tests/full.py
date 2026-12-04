# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import cas_util as cas_util_module
from RECIPE_MODULES.recipe_engine import file as file_module, path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cas_util: cas_util_module.API
    file: file_module.API
    path: path_module.API


def RunSteps(api: DEPS) -> None:
    dir_path = api.path.cleanup_dir / "dir-to-upload"
    tree = api.file.symlink_tree(dir_path)
    temp_dir = api.path.mkdtemp()
    tree.register_link(
        target=temp_dir.joinpath("path", "to", "file"),
        linkname=tree.root.joinpath("temp"),
    )
    tree.register_link(
        target=temp_dir.joinpath("path/to/file"), linkname=tree.root.joinpath("temp2")
    )
    tree.create_links("create links")
    upload_paths = [
        tree.root,
        tree.root / "my_file",
    ]
    api.cas_util.ensure()
    api.cas_util.upload(tree.root)
    api.cas_util.upload(tree.root, upload_paths, output_property="digest")
    api.cas_util.download("", api.path.cleanup_dir / "output_dir")


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")
