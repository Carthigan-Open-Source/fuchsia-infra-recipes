# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building Clang based MinGW toolchain."""

from __future__ import annotations

from PB.recipes.fuchsia.contrib.mingw import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/git_checkout",
    "fuchsia/raw_result",
    "recipe_engine/buildbucket",
    "recipe_engine/platform",
    "recipe_engine/properties",
]

PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api, props):
    api.git_checkout(props.remote, fallback_ref=props.revision)


def GenTests(api):
    yield (
        api.test("ci_linux_x64")
        + api.buildbucket.ci_build(
            project="fuchsia",
            bucket="ci",
            git_repo="https://fuchsia.googlesource.com/third_party/llvm-project",
            revision="a" * 40,
        )
        + api.platform.name("linux")
        + api.properties(
            remote="https://mingw.googlesource.com/",
            revision="a" * 40,
        )
    )
