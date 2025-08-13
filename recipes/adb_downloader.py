# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Downloads the latest stable adb from
Android Platform Tools and uploads it to CIPD."""

from __future__ import annotations

from PB.recipes.fuchsia.adb_downloader import InputProperties

DEPS = [
    "fuchsia/cas_util",
    "fuchsia/checkout",
    "fuchsia/cipd_ensure",
    "fuchsia/cipd_util",
    "recipe_engine/path",
    "recipe_engine/properties",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    checkout = api.checkout.fuchsia_with_options(
        manifest=props.manifest,
        remote=props.remote,
    )

    adb_downloader = api.cipd_ensure(
        api.resource("adb_downloader/cipd.ensure"),
        "fuchsia_internal/infra/foundation/go/adb_downloader/${platform}",
    )

    # Download and extract stable version of adb.
    download_path = api.path.mkdtemp("adb_downloader")
    args = [adb_downloader, "-out", download_path]
    api.step("download adb from Android Platform Tools", args)

    upload_path = "fuchsia_internal/infra/tools"
    upload_service = "cas" if props.dry_run else "cipd"
    with api.step.nest(f"upload adb to {upload_service}"):
        if props.dry_run:
            api.cas_util.upload(upload_path, step_name="adb")
        else:
            api.cipd_util.upload_package(
                pkg_name="adb",
                pkg_root=download_path,
                pkg_paths=[],
                search_tag={"git_revision": checkout.integration_revision},
                repository=props.remote,
                name=upload_path,
            )


def GenTests(api):
    yield (
        api.test("basic")
        + api.properties(
            dry_run=True,
            remote="https://fuchsia.googlesource.com/fuchsia",
            manifest="minimal",
        )
    )

    yield (
        api.test("cipd_upload")
        + api.properties(
            dry_run=False,
            remote="https://fuchsia.googlesource.com/fuchsia",
            manifest="minimal",
        )
    )
