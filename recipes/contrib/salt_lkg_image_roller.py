# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""
Recipe to roll the last known good fuchsia images for hardware in infrastructure.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipe_modules.fuchsia.auto_roller.options import Options

from RECIPE_MODULES.fuchsia import (
    auto_roller as auto_roller_module,
    git_checkout as git_checkout_module,
    lkg as lkg_module,
    raw_result as raw_result_module,
    yaml as yaml_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import properties as properties_module


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    auto_roller: auto_roller_module.API
    git_checkout: git_checkout_module.API
    lkg: lkg_module.API
    raw_result: raw_result_module.API
    yaml: yaml_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    auto_roller: auto_roller_module.TEST_API
    properties: properties_module.TEST_API


PROPERTIES = Options


@wrap_run_steps
def RunSteps(api: DEPS, props: Options) -> None:
    salt_path, _ = api.git_checkout(props.remote)
    lkg_path = salt_path / "pillar" / "known_good_versions.sls"

    lkg_versions = api.yaml.read_file(
        name="load current known good versions",
        file_path=lkg_path,
        test_data={
            "known_good_versions": [
                {
                    "device_type": "Astro",
                    "builder": "fuchsia/ci/foo.astro",
                    "bbid": "8793510801983021409",
                },
                {
                    "device_type": "Sherlock",
                    "builder": "fuchsia/ci/foo.sherlock",
                    "bbid": "8793512592287192865",
                },
            ]
        },
    )

    for entry in lkg_versions["known_good_versions"]:
        new_lkg = api.lkg.build(
            "get new lkg for device type %s" % entry["device_type"],
            entry["builder"],
            test_data="8793510801983021409",
        )
        entry["bbid"] = new_lkg

    api.yaml.write_file(
        name="update known good versions",
        file_path=lkg_path,
        data=lkg_versions,
    )

    api.auto_roller.attempt_roll(
        props,
        repo_dir=salt_path,
        commit_message="Rolling known good versions of device images",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    repo = "https://fuchsia.googlesource.com/infra/salt"
    yield (
        api.test("roll")
        + api.properties(
            Options(
                remote=repo,
                dry_run=False,
            )
        )
        + api.auto_roller.success()
    )
