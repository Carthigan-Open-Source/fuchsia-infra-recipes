# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/sdk",
    "recipe_engine/file",
    "recipe_engine/path",
    "recipe_engine/platform",
    "recipe_engine/step",
]


def RunSteps(api):
    api.sdk._select_image_to_download()
    api.sdk._select_arch()
    api.sdk.get_latest_version()
    api.sdk.version = "0.20200101.0.1"

    step_fail_counter = 0
    try:
        api.sdk.image_paths
    except api.step.StepFailure:
        step_fail_counter += 1

    try:
        api.sdk._fetch_sdk()
    except api.step.StepFailure:
        step_fail_counter += 1

    # Tests expect either 0 fails or 2 fails.
    assert step_fail_counter != 1
    assert api.sdk.image_paths.exist()


def GenTests(api):
    yield api.test(
        "ensure_intel_sdk",
        api.path.exists(
            api.path["cache"].join("builder/0.20200101.0.1/fuchsia_image/buildargs.gn"),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/qemu-kernel.kernel"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/storage-full.blk"
            ),
            api.path["cache"].join("builder/0.20200101.0.1/fuchsia_image/zircon-a.zbi"),
            api.path["cache"].join("builder/ssh/id_ed25519.pub"),
            api.path["cache"].join("builder/ssh/ssh_host_key.pub"),
            api.path["cache"].join("builder/ssh/ssh_config"),
        ),
    ) + api.platform("linux", 64, "intel")
    yield api.test(
        "ensure_arm_sdk",
        api.path.exists(
            api.path["cache"].join("builder/0.20200101.0.1/fuchsia_image/buildargs.gn"),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/qemu-kernel.kernel"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/storage-full.blk"
            ),
            api.path["cache"].join("builder/0.20200101.0.1/fuchsia_image/zircon-a.zbi"),
            api.path["cache"].join("builder/ssh/id_ed25519.pub"),
            api.path["cache"].join("builder/ssh/ssh_host_key.pub"),
            api.path["cache"].join("builder/ssh/ssh_config"),
        ),
    ) + api.platform("linux", 64, "arm")
    yield api.test("no_bit_match") + api.platform("linux", 32)
    yield api.test(
        "has_cache_sdk",
        api.override_step_data(
            "ensure image.check image cache content",
            api.file.listdir(
                [
                    "buildargs.gn",
                    "qemu-kernel.kernel",
                    "storage-full.blk",
                    "zircon-a.zbi",
                ]
            ),
        ),
        api.path.exists(
            api.path["cache"].join("builder/0.20200101.0.1/fuchsia_image/buildargs.gn"),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/qemu-kernel.kernel"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/storage-full.blk"
            ),
            api.path["cache"].join("builder/0.20200101.0.1/fuchsia_image/zircon-a.zbi"),
            api.path["cache"].join("builder/ssh/id_ed25519.pub"),
            api.path["cache"].join("builder/ssh/ssh_host_key.pub"),
            api.path["cache"].join("builder/ssh/ssh_config"),
        ),
    )
