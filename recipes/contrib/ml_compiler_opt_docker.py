# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Recipe for building docker images for ml-compiler-opt training"""

from PB.recipes.fuchsia.contrib.ml_compiler_opt_docker import InputProperties

DEPS = [
    "fuchsia/docker",
    "fuchsia/git_checkout",
    "fuchsia/status_check",
    "recipe_engine/context",
    "recipe_engine/properties",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    ml_dir, revision = api.git_checkout(
        repo=props.remote,
        revision=props.revision,
    )
    with api.context(cwd=ml_dir):
        api.docker.build(
            dockerfile=ml_dir.join("Dockerfile"),
            tags=[
                "ml-compiler-opt",
                "ml-compiler-opt:%s",
                revision,
            ],
        )


def GenTests(api):
    default_properties = api.properties(
        dry_run=False,
        registry_url="https://registry",
        revision="main",
        remote="https://fuchsia.googlesource.com/example",
    )
    yield api.status_check.test("default") + default_properties
