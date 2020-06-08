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
    api.sdk._select_package_to_download()
    api.sdk.get_latest_version()
    api.sdk.version = "0.20200101.0.1"
    api.sdk.image_paths
    api.sdk.package_paths

    api.sdk.authorize_zbi(
        ssh_key_path=api.path["cache"], zbi_input_path=api.sdk.image_paths.zircona
    )
    api.sdk.authorize_zbi(
        ssh_key_path=api.path["cache"],
        zbi_input_path=api.sdk.image_paths.zircona,
        zbi_output_path=api.path["cache"],
        zbi_tool_path=api.path["cache"],
    )


def GenTests(api):
    yield api.test(
        "ensure_intel_sdk",
        api.path.exists(
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/buildargs.gn"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/qemu-kernel.kernel"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/storage-full.blk"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/zircon-a.zbi"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_intel_64/pm"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_intel_64/amber-files"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_intel_64/qemu-x64.tar.gz"
            ),
        ),
    ) + api.platform("linux", 64, "intel")
    yield api.test(
        "ensure_arm_sdk",
        api.path.exists(
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_arm_64/buildargs.gn"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_arm_64/qemu-kernel.kernel"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_arm_64/storage-full.blk"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_arm_64/zircon-a.zbi"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_arm_64/pm"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_arm_64/amber-files"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_arm_64/qemu-arm64.tar.gz"
            ),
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
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/buildargs.gn"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/qemu-kernel.kernel"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/storage-full.blk"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/zircon-a.zbi"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_intel_64/pm"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_intel_64/amber-files"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_intel_64/qemu-x64.tar.gz"
            ),
        ),
    )

    yield api.test(
        "missing image file",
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
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_intel_64/pm"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_intel_64/amber-files"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_packages/linux_intel_64/qemu-x64.tar.gz"
            ),
        ),
    )

    yield api.test(
        "missing package file",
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
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/buildargs.gn"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/qemu-kernel.kernel"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/storage-full.blk"
            ),
            api.path["cache"].join(
                "builder/0.20200101.0.1/fuchsia_image/linux_intel_64/zircon-a.zbi"
            ),
        ),
    )
