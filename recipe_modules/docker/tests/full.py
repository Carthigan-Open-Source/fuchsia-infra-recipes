# Copyright 2018 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import docker as docker_module
from RECIPE_MODULES.recipe_engine import context as context_module, path as path_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    context: context_module.API
    docker: docker_module.API
    path: path_module.API


def RunSteps(api: DEPS) -> None:
    api.docker.run(
        "gcr.io/fuchsia-container-registry/testimage",
        cmd_args=["test", "cmd"],
        dir_mapping=[("/foo", "/bar")],
        cwd="/external",
        env={"var1": "1", "var2": "2"},
    )
    api.docker("push", "gcr.io/fuchsia-container-registry/image:2018-11-16-01-25")
    with api.docker.create("gcr.io/fuchsia-container-registry/testimage") as temp_copy:
        api.docker.start(temp_copy, attach=True)
        api.docker.exec(
            temp_copy, ["test", "cmd"], cwd="/external", env={"var1": "1", "var2": "2"}
        )
    with api.docker.create(
        "gcr.io/foo-fuchsia/footools", name="temp_copy"
    ) as temp_copy:
        api.docker.copy(temp_copy, ["/opt/foo/bin/setup_cmd"], api.path.cleanup_dir)
    with api.docker.create("gcr.io/foo-fuchsia/footools") as temp_copy:
        api.docker.copy(temp_copy, ["/opt/foo/bin/auth_server"], "")
    with api.context(cwd=api.path.cleanup_dir):
        api.docker.build(
            dockerfile="Dockerfile",
            cache_from="gcr.io/foo-fuchsia/footools",
            tags=["gcr.io/foo-fuchsia/footools", "gcr.io/foo-fuchsia/footools:r1"],
            build_args=["TOOLCHAIN=clang"],
        )
    api.docker.cleanup()


def GenTests(api: recipe_test_api.RecipeTestApi) -> Iterator[recipe_test_api.TestData]:
    yield api.test("example")
