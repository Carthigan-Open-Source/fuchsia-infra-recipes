# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for extracting and uploading a kzip for Fuchsia."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.kythe import InputProperties

from RECIPE_MODULES.fuchsia import (
    build as build_module,
    buildbucket_util as buildbucket_util_module,
    checkout as checkout_module,
    kythe as kythe_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    buildbucket as buildbucket_module,
    context as context_module,
    properties as properties_module,
    time as time_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    build: build_module.API
    buildbucket: buildbucket_module.API
    buildbucket_util: buildbucket_util_module.API
    checkout: checkout_module.API
    context: context_module.API
    kythe: kythe_module.API
    raw_result: raw_result_module.API
    time: time_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    kythe: kythe_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

# Indexing the `main` branch only.
KYTHE_CORPUS = "fuchsia.googlesource.com/fuchsia//main"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    # Build so we have all the generated files.
    build_results = api.build.with_options(
        checkout=checkout,
        fint_params_path=props.fint_params_path,
        # This path will eventually be present in code search so it should
        # follow what a user would expect to be the default.
        build_dir=checkout.root_dir.joinpath("out", "default"),
    )
    assert build_results is not None

    with api.context(cwd=checkout.root_dir):
        revision = checkout.project("fuchsia")["revision"]
        commit_timestamp = int(api.time.time())
        kzip_name_with_revision = (
            f"fuchsia_{build_results.set_metadata.target_arch}_{revision}+"
            f"{commit_timestamp}.kzip"
        )

    if api.buildbucket_util.is_dev_or_try:
        final_path = (
            f"testing/kythe/{api.buildbucket.build.id}/{kzip_name_with_revision}"
        )
    else:
        final_path = f"prod/{kzip_name_with_revision}"

    api.kythe.extract_and_upload(
        checkout_dir=checkout.root_dir,
        build_dir=build_results.build_dir,
        compdb_path=build_results.compdb_path,
        corpus=KYTHE_CORPUS,
        gcs_bucket=props.gcs_bucket,
        gcs_filename=final_path,
        langs=("cxx", "rust"),
        vnames_path=build_results.vnames_json_path,
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    def properties(**kwargs: Any) -> recipe_test_api.TestData:
        props = {
            "manifest": "flower",
            "remote": "https://fuchsia.googlesource.com/integration",
            "gcs_bucket": "fuchsia-kythe",
            "fint_params_path": "specs/kythe.textproto",
        }
        props.update(kwargs)
        return api.properties(InputProperties(**props))

    yield api.buildbucket_util.test("basic") + properties() + api.kythe.valid()

    yield (
        api.buildbucket_util.test("try", tryjob=True) + properties() + api.kythe.valid()
    )
