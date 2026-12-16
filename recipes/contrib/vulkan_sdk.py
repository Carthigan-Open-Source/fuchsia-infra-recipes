# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for downloading and packaging Vulkan SDK."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import recipe_api, recipe_test_api

from PB.recipes.fuchsia.contrib.vulkan_sdk import InputProperties

from RECIPE_MODULES.fuchsia import (
    cipd_util as cipd_util_module,
    raw_result as raw_result_module,
)
from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps
from RECIPE_MODULES.recipe_engine import (
    archive as archive_module,
    path as path_module,
    properties as properties_module,
    step as step_module,
    url as url_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    archive: archive_module.API
    cipd_util: cipd_util_module.API
    path: path_module.API
    raw_result: raw_result_module.API
    step: step_module.API
    url: url_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    properties: properties_module.TEST_API


PROPERTIES = InputProperties

# These target spellings are used by Vulkan SDK.
PLATFORMS_TO_TARGETS = {
    "linux-amd64": "linux-x86_64",
    "mac-amd64": "macos",
}
PLATFORMS = PLATFORMS_TO_TARGETS.keys()

URL_TEMPLATE = "https://sdk.lunarg.com/sdk/download/{0}/{1}/vulkansdk-{2}-{0}.tar.gz"


@wrap_run_steps
def RunSteps(api: DEPS, props: InputProperties) -> None:
    for platform in PLATFORMS:
        with api.step.nest(platform):
            url = URL_TEMPLATE.format(
                props.version, platform.split("-")[0], PLATFORMS_TO_TARGETS[platform]
            )
            sdk_tarball = api.path.start_dir / f"vulkansdk-{platform}.tar.gz"
            api.url.get_file(url, sdk_tarball, step_name="fetch sdk")
            sdk_path = api.path.start_dir / f"vulkansdk-{platform}"
            api.archive.extract("extract sdk", sdk_tarball, sdk_path)

            pkg_dir = sdk_path.joinpath(
                {
                    "linux-amd64": props.version,
                    "mac-amd64": "vulkansdk-macos-" + props.version,
                }[platform]
            )
            api.cipd_util.upload_package(
                f"fuchsia/third_party/vulkansdk/{platform}",
                pkg_dir,
                search_tag={"version": props.version},
            )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic") + api.properties(InputProperties(version="1.1.92.1"))
