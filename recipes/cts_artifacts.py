# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for building and publishing CTS artifacts.

TODO(atyfto): Consider generalizing this recipe with prebuilt_host_tool.py.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, cast

from recipe_engine import config_types, recipe_api, recipe_test_api

from PB.recipes.fuchsia.cts_artifacts import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    cipd_util as cipd_util_module,
    raw_result as raw_result_module,
    release as release_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    path as path_module,
    properties as properties_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    buildbucket: buildbucket_module.API
    checkout: checkout_module.API
    cipd_util: cipd_util_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    release: release_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    properties: properties_module.TEST_API
    release: release_module.TEST_API


PROPERTIES = InputProperties


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest, remote=props.remote
    )

    cipd_package_ref = "latest"
    sdk_id = None
    gitiles_commit = api.buildbucket.build.input.gitiles_commit
    if gitiles_commit.project == "integration" and (
        gitiles_commit.ref.startswith("refs/heads/releases/")
        or gitiles_commit.ref.startswith("refs/heads/compat/")
    ):
        integration_root = checkout.root_dir / "integration"
        release_version = api.release.get_current_release_version(integration_root)
        sdk_id = str(release_version) if release_version else None

        cipd_package_ref = gitiles_commit.ref.removeprefix(
            "refs/heads/releases/"
        ).removeprefix("refs/heads/")

    # TODO(87346): This allows us to soft-transition the canary CTS roller from
    # the 'latest' ref to the 'canary' ref.
    cipd_package_refs = (cipd_package_ref,)
    if cipd_package_ref == "canary":
        cipd_package_refs = ("canary", "latest")

    build_results = api.build.with_options(
        checkout=checkout,
        fint_params_path=props.fint_params_path,
        sdk_id=sdk_id,
    )
    assert build_results is not None

    artifacts_file_path = build_results.ctf_artifacts_file_path
    artifact_file_directory = cast(
        config_types.Path, api.path.dirname(artifacts_file_path)
    )
    assert build_results.ctf_artifacts

    api.cipd_util.upload_package(
        props.cipd_package,
        artifact_file_directory,
        pkg_paths=build_results.ctf_artifacts,
        search_tag={"git_revision": api.buildbucket.build.input.gitiles_commit.id},
        refs=cipd_package_refs,
        repository=props.remote,
        step_name="upload cts artifacts to cipd",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "manifest": "flower",
            "remote": "https://fuchsia.googlesource.com/integration",
            "cipd_package": "fuchsia/cts/{platform}",
            "fint_params_path": "cts-artifacts.textproto",
        }
        props.update(kwargs)
        return api.properties(InputProperties(**props))

    yield (
        api.buildbucket_util.test(
            "milestone",
            repo="integration",
            git_ref="refs/heads/compat/5",
        )
        + properties()
        + api.release.ref_to_release_version("releases/5.20210102.3.1")
    )
    yield (
        api.buildbucket_util.test(
            "canary",
            repo="integration",
            git_ref="refs/heads/releases/canary",
        )
        + properties()
        + api.release.ref_to_release_version("releases/5.20210102.3.1")
    )

    yield api.buildbucket_util.test("ci", repo="fuchsia") + properties()
    yield api.buildbucket_util.test("cq", tryjob=True, repo="fuchsia") + properties()
