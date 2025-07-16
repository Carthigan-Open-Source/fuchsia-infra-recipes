# Copyright 2025 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from __future__ import annotations

from PB.recipes.fuchsia.starnix_docker import InputProperties

DEPS = [
    "fuchsia/checkout",
    "fuchsia/cipd_util",
    "recipe_engine/context",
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
    with api.context(cwd=checkout.root_dir / props.dockerfile_path):
        api.step(
            "build amd64 container",
            cmd=[
                "docker",
                "buildx",
                "build",
                "--platform",
                "linux/amd64",
                "--load",
                "-t",
                "alpine-amd64",
                ".",
            ],
        )
        api.step(
            "build arm64 container",
            cmd=[
                "docker",
                "buildx",
                "build",
                "--platform",
                "linux/arm64",
                "--load",
                "-t",
                "alpine-arm64",
                ".",
            ],
        )

    amd64 = api.path.mkdtemp("amd64")
    arm64 = api.path.mkdtemp("arm64")

    api.step(
        "save amd64 containers",
        cmd=[
            "docker",
            "save",
            "-o",
            amd64 / "alpine.tar",
            "alpine-amd64:latest",
        ],
    )

    api.step(
        "save arm64 container",
        cmd=[
            "docker",
            "save",
            "-o",
            arm64 / "alpine.tar",
            "alpine-arm64:latest",
        ],
    )

    if not props.dry_run:
        api.cipd_util.upload_package(
            "fuchsia/starnix/alpine-image-amd64",
            amd64,
            search_tag={"git_revision": checkout.integration_revision},
            repository=props.remote,
            step_name="Upload amd64 alpine image",
        )

        api.cipd_util.upload_package(
            "fuchsia/starnix/alpine-image-arm64",
            arm64,
            search_tag={"git_revision": checkout.integration_revision},
            repository=props.remote,
            step_name="Upload arm64 alpine image",
        )


def GenTests(api):
    yield (
        api.test("dry_run")
        + api.properties(
            remote="https://fuchsia.googlesource.com/fuchsia",
            manifest="fuchsia",
            dockerfile_path="src/starnix/containers/alpine",
            dry_run=True,
        )
    )
    yield (
        api.test("basic")
        + api.properties(
            remote="https://fuchsia.googlesource.com/fuchsia",
            manifest="fuchsia",
            dockerfile_path="src/starnix/containers/alpine",
            dry_run=False,
        )
    )
