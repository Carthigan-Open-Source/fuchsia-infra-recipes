# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


class EmuApi(recipe_api.RecipeApi):
    def is_emulator_type(self, device_type):
        """Determines if the given device is an emulator.

        Args:
          device_type (str): The device to check.
        """
        return device_type in ["AEMU", "QEMU", "crosvm"]

    def add_aemu_to_ensure_file(self, ensure_file, checkout, subdir=None):
        self._add_to_ensure_file(
            ensure_file,
            "fuchsia/third_party/android/aemu/release/${platform}",
            checkout,
            subdir=subdir,
        )

    def add_crosvm_to_ensure_file(self, ensure_file, checkout, subdir=None):
        self._add_to_ensure_file(
            ensure_file,
            "fuchsia/third_party/crosvm/${platform}",
            checkout,
            subdir=subdir,
        )

    def add_qemu_to_ensure_file(self, ensure_file, checkout, subdir=None):
        self._add_to_ensure_file(
            ensure_file, "fuchsia/third_party/qemu/${platform}", checkout, subdir=subdir
        )

    def add_edk2_to_ensure_file(self, ensure_file, checkout, subdir=None):
        self._add_to_ensure_file(
            ensure_file, "fuchsia/third_party/edk2", checkout, subdir=subdir
        )

    def _add_to_ensure_file(self, ensure_file, package, checkout, subdir=None):
        with self.m.context(cwd=checkout):
            emu_version = self.m.jiri.package([package])[0]["version"]
        ensure_file.add_package(package, emu_version, subdir=subdir)

    def get_memory_for_variant(self, build_results):
        variants = ("asan", "asan-ubsan", "coverage", "coverage-rust", "profile")
        # TODO(fxbug.dev/74006): This test requires more memory. Remove when
        # there's a more proper solution (tracked by fxbug.dev/75686). Only x64
        # supports 16GB. The max amount of memory supported on arm64 is 8GB.
        if (
            "coverage-rust" in build_results.set_metadata.variants
            or "coverage" in build_results.set_metadata.variants
        ) and build_results.set_metadata.target_arch == "x64":
            return 16384
        if [v for v in variants if v in build_results.set_metadata.variants]:
            return 8192
        return 4096

    def get_virtual_device_spec_for_variant(self, build_results):
        # The default virtual device specs available in a product bundle and
        # their respective memory size/cpu count are:
        #
        #   virtual_device_recommended (default): 4GB, 4cpu
        #   virtual_device_large: 8GB, 4cpu
        #   virtual_device_xlarge: 28GB, 8cpu
        variants = ("asan", "asan-ubsan", "coverage", "coverage-rust", "profile")
        # Only x64 supports 28GB. The max amount of memory supported on arm64 is
        # 8GB.
        if (
            "coverage-rust" in build_results.set_metadata.variants
            or "coverage" in build_results.set_metadata.variants
        ) and build_results.set_metadata.target_arch == "x64":
            return "virtual_device_xlarge"
        if [
            v for v in variants if v in build_results.set_metadata.variants
        ] or build_results.set_metadata.target_arch == "riscv64":
            return "virtual_device_large"
        return "virtual_device_recommended"
