# Copyright 2018 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_test_api

from PB.go.fuchsia.dev.fuchsia.tools.integration.fint.proto import (
    set_artifacts as fint_set_artifacts_pb2,
)

# A placeholder option for a ZBI test to choose its own QEMU kernel to be used.
QEMU_KERNEL_OVERRIDE_LABEL_FUCHSIA = "//build/images:qemu_kernel_override"
QEMU_KERNEL_OVERRIDE_LABEL_ZIRCON = "//zircon/kernel:qemu_kernel_override"


class FuchsiaBuildTestApi(recipe_test_api.RecipeTestApi):
    def test(
        self,
        name,
        target="x64",
        variants=(),
        build_type="debug",
        product="products/core.gni",
        board="boards/x64.gni",
        tryjob=False,
        properties=None,
        create_shards=True,
        with_multipliers=False,
        status="success",
        git_repo="https://fuchsia.googlesource.com/fuchsia",
        affected_tests_no_work=None,
    ):
        """Returns a test case appropriate for yielding from GenTests().

        Provides default property values for the common cases.

        Args:
          name: Test name.
          target (str): A build target (e.g., 'x64' or 'arm64').
          build_type (str): A build type (e.g., 'debug' or 'release')
          variants (sequence[str]): Variant selectors to pass to GN.
          packages (sequence[str]): A sequence of packages to pass to GN to build
          product (str): A product to pass to GN to build.
          board (str): A board to pass to GN to build.
          properties (dict): A dict of properties to override for this test.
          create_shards (bool): Whether to create test shards.
          with_multipliers (bool): Whether to create multiplier shards. If true,
            create_shards must also be true; otherwise, it will be ignored.
          status (str): One of 'success' (default), 'failure', or
            'infra_failure'. The result of the test case will be required to
            match this.
        git_repo (str): Repo URL to set in the BuildBucket input.

        Returns:
          TestData object.
        """
        final_properties = {
            "target": target,
            "variants": list(variants),
            "build_type": build_type,
            "product": product,
            "board": board,
        }
        # Provided properties override the defaults.
        properties = properties or {}
        final_properties.update(properties)

        # Assemble the return value.
        ret = self.m.status_check.test(name, status=status)

        # Add buildbucket properties
        if tryjob:
            ret += self.m.buildbucket.try_build(project="fuchsia", git_repo=git_repo,)
            if affected_tests_no_work is not None:
                ret += self.step_data(
                    "find affected tests", self.m.json.output(affected_tests_no_work),
                )
        else:
            final_properties["gcs_bucket"] = "###fuchsia-build###"
            ret += self.m.buildbucket.ci_build(project="fuchsia", git_repo=git_repo,)

        ret += self.m.properties(**final_properties)

        if create_shards:
            shards = [
                self.m.testsharder.shard(
                    name="Vim2",
                    tests=[self.m.testsharder.test("test", os="linux"),],
                    dimensions=dict(device_type="Khadas Vim2 Max"),
                ),
            ]
            if with_multipliers:
                shards.append(
                    self.m.testsharder.shard(
                        name="multiplied:Vim2-test",
                        tests=[
                            self.m.testsharder.test("test", os="linux")
                            for _ in range(2)
                        ],
                        dimensions=dict(device_type="Khadas Vim2 Max"),
                    ),
                )
            ret += self.create_shards_step_data(shards=shards)
        return ret

    def mock_image_manifest(self):
        """Returns a mock image manifest.

        Args:
          arch (str): The target architecture of the build.
        """
        return [
            {
                "name": "zircon-a",
                "type": "zbi",
                "path": "fuchsia.zbi",
                "bootserver_pave": ["--boot", "--zircona"],
            },
            {"name": "overnet", "type": "zbi", "path": "overnet.zbi",},
            {"name": "storage-full", "type": "blk", "path": "fvm.blk",},
            {
                "name": "storage-sparse",
                "type": "blk",
                "path": "fvm.sparse.blk",
                "bootserver_pave": ["--fvm"],
            },
            {
                "name": "efi",
                "type": "blk",
                "path": "fuchsia.esp.blk",
                "bootserver_pave": ["--efi"],
            },
            {
                "name": "netboot",
                "type": "zbi",
                "path": "netboot.zbi",
                "bootserver_netboot": ["--boot"],
            },
            {"name": "qemu-kernel", "path": "multiboot.bin", "type": "kernel"},
            {
                "name": "zircon-r",
                "type": "zbi",
                "path": "zircon-r.zbi",
                "bootserver_pave": ["--zircon-r"],
            },
            {
                "name": "zircon-r",
                "type": "zbi",
                "path": "zedboot.zbi",
                "bootserver_pave_zedboot": ["--zircona"],
            },
            {
                # This entry is relevant to zbi_test.py in which mock_zbi_test
                # below is used with override=True.
                "name": "qemu-kernel-override-fuchsia",
                "path": "multiboot-override-fuchsia.bin",
                "type": "bin",
                "label": QEMU_KERNEL_OVERRIDE_LABEL_FUCHSIA,
            },
            {
                # This entry is relevant to zbi_test.py in which mock_zbi_test
                # below is used with override=True.
                "name": "qemu-kernel-override-zircon",
                "path": "multiboot-override-zircon.bin",
                "type": "bin",
                "label": QEMU_KERNEL_OVERRIDE_LABEL_ZIRCON,
            },
            {"name": "paver-script", "path": "pave.sh", "type": "script",},
            {
                "name": "uefi-disk",
                "path": "obj/build/images/uefi_disk.img",
                "type": "blk",
            },
        ]

    def mock_test_spec_manifest(self):
        """Returns a mock manifest of test specs in a build."""
        return [
            {
                "test": {
                    "name": "foo_tests",
                    "label": "//public/lib/foo:foo_tests(//some/toolchain)",
                    "os": "linux",
                    "path": "path/on/disk/to/test",
                }
            },
            {
                "test": {
                    "name": "bar_unittests",
                    "label": "//lib/bar:bar_unittests(//some/toolchain)",
                    "os": "fuchsia",
                    "path": "path/on/fuchsia/to/test",
                }
            },
        ]

    def mock_triage_sources_manifest(self):
        """Returns a mock triage_sources.json file."""
        return ["../../config.triage", "../../other/config.triage"]

    def create_shards_step_data(self, shards):
        """Returns mock step data for test shards.

        This should be used by any test which expects to shard tests.

        Args:
          shards (seq[api.testsharder.Shard]): A set of example shards which should
            be used as step data for the result of invoking the testsharder.

        Returns:
          RecipeTestApi.step_data for the extract_results step.
        """
        return self.m.testsharder.execute(step_name="create test shards", shards=shards)

    def mock_zbi_test(self, target, override=False, zircon=False):
        ret = {
            "cpu": target,
            "name": "zbi-test-{}".format(target),
            "type": "zbi",
            "success_string": "purple monkey dishwasher",
            "path": "zbi-test-{}.zbi".format(target),
            "device_types": ["QEMU", "AEMU", "DEVICE_TYPE"],
            "timeout": 60,
        }
        if override:  # pragma: no cover
            ret["qemu_kernel_label"] = (
                QEMU_KERNEL_OVERRIDE_LABEL_ZIRCON
                if zircon
                else QEMU_KERNEL_OVERRIDE_LABEL_FUCHSIA
            )
        return ret

    def fint_set_artifacts(self, **kwargs):
        return self.step_data(
            "build.read fint set artifacts",
            self.m.file.read_proto(fint_set_artifacts_pb2.SetArtifacts(**kwargs)),
        )
