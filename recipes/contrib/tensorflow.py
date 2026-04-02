# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Recipe for downloading and packaging libtensorflow."""

from __future__ import annotations

from PB.recipes.fuchsia.contrib.tensorflow import InputProperties

from RECIPE_MODULES.fuchsia.raw_result.api import wrap_run_steps

DEPS = [
    "fuchsia/cipd_util",
    "fuchsia/raw_result",
    "recipe_engine/archive",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
    "recipe_engine/url",
]

PROPERTIES = InputProperties

# These target spellings are used by libtensorflow.
PLATFORMS_TO_TARGETS = {
    "linux-amd64": "linux-x86_64",
    "mac-amd64": "darwin-x86_64",
    "windows-amd64": "windows-x86_64",
}
PLATFORMS = sorted(PLATFORMS_TO_TARGETS.keys())

URL_TEMPLATE = "https://storage.googleapis.com/tensorflow/libtensorflow/libtensorflow-cpu-{0}-{1}.{2}"


@wrap_run_steps
def RunSteps(api, props):
    for platform in PLATFORMS:
        with api.step.nest(platform):
            extension = "zip" if platform.startswith("windows") else "tar.gz"
            pkg_url = URL_TEMPLATE.format(
                PLATFORMS_TO_TARGETS[platform], props.version, extension
            )
            pkg_file = api.path.start_dir / f"libtensorflow-{platform}.{extension}"
            api.url.get_file(pkg_url, pkg_file, step_name="fetch libtensorflow")
            pkg_dir = api.path.start_dir / f"libtensorflow-{platform}"
            api.archive.extract("extract libtensorflow", pkg_file, pkg_dir)

            api.cipd_util.upload_package(
                f"fuchsia/third_party/libtensorflow/{platform}",
                pkg_dir,
                search_tag={"version": props.version},
            )


def GenTests(api):
    yield api.test("basic") + api.properties(version="2.5.0")
