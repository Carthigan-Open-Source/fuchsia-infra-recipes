# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building docker images for ml-compiler-opt training"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.ml_compiler_opt_docker import InputProperties

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    docker as docker_module,
    git_checkout as git_checkout_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    properties as properties_module,
    url as url_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    buildbucket: buildbucket_module.API
    context: context_module.API
    docker: docker_module.API
    git_checkout: git_checkout_module.API
    raw_result: raw_result_module.API
    url: url_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    gitiles_commit = api.buildbucket.build.input.gitiles_commit
    if (
        gitiles_commit
        and gitiles_commit.host
        and gitiles_commit.project
        and gitiles_commit.id
    ):
        props.remote = f"https://{gitiles_commit.host}/{gitiles_commit.project}"
        props.revision = gitiles_commit.id
    ml_dir, revision = api.git_checkout(
        repo=props.remote,
        revision=props.revision,
    )
    container_tag = api.url.join(props.registry_url, "ml-compiler-opt")
    with api.context(cwd=ml_dir):
        try:
            api.docker.build(
                dockerfile=ml_dir / "Dockerfile",
                tags=[
                    container_tag,
                    container_tag + ":" + revision,
                ],
            )
            api.docker("push", container_tag)
            api.docker("push", container_tag + ":" + revision)
        finally:
            api.docker.cleanup()


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    default_properties = api.properties(
        InputProperties(
            dry_run=False,
            registry_url="us-central1-docker.pkg.dev/fuchsia-artifacts/fuchsia-clang-mlgo",
            revision="main",
            remote="https://fuchsia.googlesource.com/example",
        )
    )
    buildset_properties = api.properties(
        InputProperties(
            dry_run=False,
            registry_url="us-central1-docker.pkg.dev/fuchsia-artifacts/fuchsia-clang-mlgo",
            remote="https://fuchsia.googlesource.com/fuchsia",
        )
    )

    yield api.test("default") + default_properties
    yield (
        api.buildbucket_util.test("with_buildset", repo="fuchsia", revision="a" * 40)
        + buildset_properties
    )
