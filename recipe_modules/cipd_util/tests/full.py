# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cipd_util",
    "recipe_engine/cipd",
    "recipe_engine/path",
    "recipe_engine/platform",
]


def RunSteps(api):
    assert api.cipd_util.platform_name == "linux-amd64"

    source_dir = api.path["start_dir"]
    ensure_file = source_dir.join("cipd.ensure")
    upload_paths = [
        source_dir,
        source_dir.join("my_file"),
    ]
    api.cipd_util.update_packages(
        "update packages",
        ensure_file=ensure_file,
        packages=["fuchsia/bar/${platform}", "fuchsia/baz/${platform}"],
        version="git_revision:abc1234",
    )
    api.cipd_util.upload_package(
        "fuchsia/foo/${platform}",
        source_dir,
        pkg_paths=upload_paths,
        search_tag={"git_revision": "abc1234"},
        repository="https://fuchsia.googlesource.com/tools",
        metadata=[("version", "abc1234"), api.cipd.Metadata("extra_tag", "value")],
    )
    api.cipd_util.get_packages("get packages", ensure_file=ensure_file)
    api.cipd_util.get_platforms("get platforms", ensure_file=ensure_file)

    api.cipd_util.hardlink_tree(source_dir)


def GenTests(api):
    pkg = "fuchsia/foo/${platform}"
    revision = "abc1234"
    platforms = ["linux-amd64", "linux-arm64", "mac-amd64"]

    yield (
        api.buildbucket_util.test("basic")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
        + api.cipd_util.get_packages(
            "get packages",
            packages=["fuchsia/foo"],
        )
        + api.cipd_util.get_platforms(
            "get platforms",
            platforms=[],
        )
    )

    yield api.buildbucket_util.test("tryjob", tryjob=True)

    yield (
        api.buildbucket_util.test("existing_package")
        + api.step_data(
            f"cipd.cipd search {pkg} git_revision:{revision}",
            api.cipd.example_search(pkg),
        )
        + api.cipd_util.get_platforms(
            "get platforms",
            platforms=platforms,
        )
        + api.cipd_util.update_packages(
            "update packages",
            packages=["fuchsia/bar/${platform}", "fuchsia/baz/${platform}"],
        )
    )
