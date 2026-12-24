# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe to build the Linux host sysroot and upload it to CIPD."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.linux_sysroot import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    cipd_util as cipd_util_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    cipd_util: cipd_util_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    bb_build = api.buildbucket.build

    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    build_results = api.build.with_options(
        checkout=checkout, fint_params_path=props.fint_params_path
    )
    assert build_results is not None

    lockfile = checkout.root_dir.joinpath(
        "tools", "debroot", "cmd", f"{props.release or 'packages'}.lock"
    )
    sysroot_dir = api.path.mkdtemp("sysroot")
    debroot = build_results.tool("debroot")
    api.step(
        "generate sysroot",
        [debroot, "install", "-out", sysroot_dir, lockfile],
    )

    commit = bb_build.input.gitiles_commit
    repository = f"https://{commit.host}/{commit.project}"
    api.cipd_util.upload_package(
        f"fuchsia/third_party/sysroot/{props.release or 'linux'}",
        sysroot_dir,
        search_tag={"git_revision": commit.id},
        repository=repository,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.buildbucket_util.test("basic")
        + api.properties(
            InputProperties(
                manifest="minimal",
                remote="https://fuchsia.googlesource.com/fuchsia",
                fint_params_path="specs/linux-sysroot.textproto",
            )
        )
    )
