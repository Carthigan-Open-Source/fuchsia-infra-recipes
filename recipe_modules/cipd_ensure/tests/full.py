# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import cipd_ensure as cipd_ensure_module
from RECIPE_MODULES.recipe_engine import (
    cipd as cipd_module,
    file as file_module,
    path as path_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    cipd: cipd_module.API
    cipd_ensure: cipd_ensure_module.API
    file: file_module.API
    path: path_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    cipd_ensure: cipd_ensure_module.TEST_API


def RunSteps(api: DEPS) -> None:
    ensure_file = api.cipd.EnsureFile()
    ensure_file.add_package("infra/tool/${platform}", "version:1")
    ensure_file_path = api.path.start_dir / "cipd.ensure"

    api.cipd_ensure.get_packages("get packages", ensure_file_path)
    api.cipd_ensure.get_platforms("get platforms", ensure_file_path)
    api.cipd_ensure.update_packages(
        "update packages",
        ensure_file=ensure_file_path,
        packages=["infra/tool/${platform}"],
        version="version:2",
    )
    api.file.write_text(
        "write ensure file",
        ensure_file_path,
        ensure_file.render(),
    )
    api.cipd_ensure(ensure_file_path, "infra/tool/${platform}")

    roller_metadata_path = api.path.start_dir / "roller_metadata.json"
    api.cipd_ensure.get_roller_metadata(roller_metadata_path)


def GenTests(
    api: TEST_DEPS,
) -> Iterator[recipe_test_api.TestData]:
    yield (
        api.test("basic")
        + api.cipd_ensure.get_packages(
            "get packages",
            {"infra/tool/${platform}": "version:1"},
        )
        + api.cipd_ensure.get_platforms(
            "get platforms",
            ["linux-amd64", "linux-arm64", "mac-amd64"],
        )
        + api.cipd_ensure.update_packages(
            "update packages",
            ["infra/tool/${platform}"],
        )
    )

    yield (
        api.test("no_platforms")
        + api.cipd_ensure.get_platforms(
            "get platforms",
            [],
        )
    )
