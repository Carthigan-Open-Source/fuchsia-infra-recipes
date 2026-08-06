# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from recipe_engine import post_process

from PB.recipe_modules.fuchsia.cipd_util.tests.upload import InputProperties

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/cipd_util",
    "recipe_engine/cipd",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/properties",
]
INLINE_PROPERTIES_PROTO = """
message InputProperties {
    bool fail_if_exists = 1;
    bool single_search_tag = 2;
}
"""

PROPERTIES = InputProperties


def RunSteps(api, props):
    assert api.cipd_util.platform_name == "linux-amd64"
    source_dir = api.path.start_dir
    upload_paths = [
        source_dir,
        source_dir / "my_file",
    ]
    search_tag = (
        {"git_revision": "abc1234"}
        if props.single_search_tag
        else {"git_revision": "abc1234", "rust_revision": "1" * 40}
    )
    api.cipd_util.upload_package(
        "fuchsia/foo/${platform}",
        source_dir,
        pkg_paths=upload_paths,
        search_tag=search_tag,
        repository="https://fuchsia.googlesource.com/tools",
        metadata=[("version", "abc1234"), api.cipd.Metadata("extra_tag", "value")],
        fail_if_exists=props.fail_if_exists,
        tags={"key": "value"},
    )
    api.cipd_util.hardlink_tree(source_dir)


def GenTests(api):
    pkg = "fuchsia/foo/${platform}"
    revision_git = "abc1234"
    revision_rust = "1" * 40

    yield (
        api.buildbucket_util.test("basic")
        + api.platform.name("linux")
        + api.platform.arch("intel")
        + api.platform.bits(64)
    )

    yield api.buildbucket_util.test("tryjob", tryjob=True)

    yield (
        api.buildbucket_util.test("existing_package_first_tag_match")
        + api.step_data(
            f"cipd.cipd search {pkg} git_revision:{revision_git}",
            api.cipd.example_search(pkg),
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"cipd.cipd search {pkg} rust_revision:{revision_rust}",
        )
    )

    yield (
        api.buildbucket_util.test(
            "existing_package_first_tag_match_fail_if_exists", status="FAILURE"
        )
        + api.step_data(
            f"cipd.cipd search {pkg} git_revision:{revision_git}",
            api.cipd.example_search(pkg),
        )
        + api.properties(
            fail_if_exists=True,
        )
        + api.post_process(
            post_process.DoesNotRun,
            f"cipd.cipd search {pkg} rust_revision:{revision_rust}",
        )
    )

    yield (
        api.buildbucket_util.test(
            "existing_package_second_tag_match_fail_if_exists", status="FAILURE"
        )
        + api.step_data(
            f"cipd.cipd search {pkg} rust_revision:{revision_rust}",
            api.cipd.example_search(pkg),
        )
        + api.properties(
            fail_if_exists=True,
        )
        + api.post_process(
            post_process.MustRun,
            f"cipd.cipd search {pkg} git_revision:{revision_git}",
        )
        + api.post_process(
            post_process.MustRun,
            f"cipd.cipd search {pkg} rust_revision:{revision_rust}",
        )
    )

    yield (
        api.buildbucket_util.test("existing_package_second_tag_match")
        + api.step_data(
            f"cipd.cipd search {pkg} rust_revision:{revision_rust}",
            api.cipd.example_search(pkg),
        )
        + api.post_process(
            post_process.MustRun,
            f"cipd.cipd search {pkg} git_revision:{revision_git}",
        )
        + api.post_process(
            post_process.MustRun,
            f"cipd.cipd search {pkg} rust_revision:{revision_rust}",
        )
        + api.post_process(post_process.MustRun, "cipd.package is up-to-date")
        + api.post_process(post_process.DoesNotRun, f"cipd.register {pkg}")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("single_tag_existing")
        + api.properties(single_search_tag=True)
        + api.step_data(
            f"cipd.cipd search {pkg} git_revision:{revision_git}",
            api.cipd.example_search(pkg),
        )
        + api.post_process(post_process.MustRun, "cipd.package is up-to-date")
        + api.post_process(post_process.DoesNotRun, f"cipd.register {pkg}")
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "single_tag_existing_fail_if_exists", status="FAILURE"
        )
        + api.properties(single_search_tag=True, fail_if_exists=True)
        + api.step_data(
            f"cipd.cipd search {pkg} git_revision:{revision_git}",
            api.cipd.example_search(pkg),
        )
        + api.post_process(post_process.DropExpectation)
    )
