# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/cipd_util",
    "fuchsia/status_check",
    "recipe_engine/cipd",
    "recipe_engine/json",
    "recipe_engine/path",
    "recipe_engine/platform",
]


def RunSteps(api):
    assert api.cipd_util.platform_name == "linux-amd64"

    source_dir = api.path["start_dir"]
    upload_paths = [
        api.cipd_util.DirectoryPath(source_dir),
        api.cipd_util.FilePath(source_dir.join("my_file")),
    ]
    api.cipd_util.upload_package(
        "fuchsia/foo/${platform}",
        source_dir,
        upload_paths,
        {"git_revision": "abc1234"},
        "tools",
        metadata=[("version", "abc1234"), api.cipd.Metadata("extra_tag", "value")],
    )


def GenTests(api):
    yield (
        api.status_check.test("basic")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
    )
    yield (
        api.status_check.test("no_existing_package")
        + api.step_data(
            "cipd.cipd search fuchsia/foo/${platform} git_revision:" + "abc1234",
            api.json.output({"result": []}),
        )
    )
