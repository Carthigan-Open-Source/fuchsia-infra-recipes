# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/vdl",
    "recipe_engine/path",
]


def RunSteps(api):
    # Update cipd package tag
    api.vdl.set_aemu_cipd_tag(
        tag="git_revision:825431f5e4eb46770606ad91697974348d3706da"
    )
    api.vdl.set_vdl_cipd_tag(tag="g3-revision:vdl_fuchsia_20200729_RC00")
    assert api.vdl.vdl_path
    assert api.vdl.aemu_dir
    assert api.vdl.create_device_proto(horizontal_resolution=10)
    assert api.vdl.device_proto_path

    api.vdl.get_image_paths(sdk_version="0.20200101.0.1")
    api.vdl.get_package_paths(sdk_version="0.20200101.0.1")
    api.vdl.gen_ssh_files()


def GenTests(api):
    yield api.test(
        "ensure_vdl",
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
            api.path["cache"].join("builder/ssh/id_ed25519.pub"),
            api.path["cache"].join("builder/ssh/id_ed25519"),
            api.path["cache"].join("builder/ssh/ssh_host_key.pub"),
            api.path["cache"].join("builder/ssh/ssh_host_key"),
        ),
    )

    yield api.test(
        "vdl missing image files",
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
            api.path["cache"].join("builder/ssh/id_ed25519.pub"),
            api.path["cache"].join("builder/ssh/id_ed25519"),
            api.path["cache"].join("builder/ssh/ssh_host_key.pub"),
        ),
    )
    yield api.test(
        "vdl missing package files",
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
            api.path["cache"].join("builder/ssh/id_ed25519.pub"),
            api.path["cache"].join("builder/ssh/id_ed25519"),
            api.path["cache"].join("builder/ssh/ssh_host_key.pub"),
        ),
    )
    yield api.test(
        "vdl missing ssh files",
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
