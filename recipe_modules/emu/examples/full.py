# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/build",
    "fuchsia/checkout",
    "fuchsia/emu",
    "recipe_engine/cipd",
    "recipe_engine/path",
]


def RunSteps(api):
    api.emu.is_emulator_type("AEMU")
    api.emu.is_emulator_type("QEMU")

    ensure_file = api.cipd.EnsureFile()
    checkout_root = api.path["start_dir"]

    api.emu.add_aemu_to_ensure_file(ensure_file, checkout=checkout_root, subdir="aemu")
    api.emu.add_qemu_to_ensure_file(ensure_file, checkout=checkout_root, subdir="qemu")

    fuchsia_build_dir = checkout_root.join("out", "not-default")
    gn_results = api.build.gn_results(fuchsia_build_dir)

    checkout = api.checkout.CheckoutResults(
        checkout_root,
        snapshot_file=api.path["start_dir"].join("snapshot"),
        release_version=None,
        source_info={},
    )
    build_results = api.build.build_results(
        checkout,
        "arm64",
        ["host_asan"],
        None,
        None,
        None,
        None,
        None,
        gn_results,
        None,
    )
    api.emu.get_memory_for_variant(build_results)
    build_results = api.build.build_results(
        checkout, "arm64", ["asan"], None, None, None, None, None, gn_results, None,
    )
    api.emu.get_memory_for_variant(build_results)


def GenTests(api):
    yield api.emu.test("default")
