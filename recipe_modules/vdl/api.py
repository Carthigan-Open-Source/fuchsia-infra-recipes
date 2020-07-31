# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

VDL_CIPD_PREFIX = "fuchsia_internal/vdl/${platform}"
DEFAULT_VDL_VERSION_TAG = "latest"
DEFAULT_AEMU_VERSION_TAG = "git_revision:1e1851f8e59d8722f219bcc115d7d26288b246a9"


_DEVICE_SPEC_TEMPLATE = """
device_spec {{
  horizontal_resolution: {horizontal_resolution}
  vertical_resolution: {vertical_resolution}
  vm_heap: {vm_heap}
  ram: {ram}
  cache: {cache}
  screen_density: {screen_density}
}}
"""


class VDLApi(recipe_api.RecipeApi):
    """Fetches VDL and AEMU to start FEMU."""

    def __init__(self, *args, **kwargs):
        super(VDLApi, self).__init__(*args, **kwargs)
        self._aemu_version_tag = DEFAULT_AEMU_VERSION_TAG
        self._vdl_version_tag = DEFAULT_VDL_VERSION_TAG
        self._vdl_path = None
        self._aemu_dir = None
        self._device_proto_path = None

    def _ensure_vdl(self):
        """Fetches and installs VDL from CIPD."""
        with self.m.step.nest("ensure vdl"):
            with self.m.context(infra_steps=True):
                ensure_file = self.m.cipd.EnsureFile()
                ensure_file.add_package(VDL_CIPD_PREFIX, self._vdl_version_tag)
                cache_path = self.m.buildbucket.builder_cache_path.join("vdl")
                self.m.cipd.ensure(root=cache_path, ensure_file=ensure_file)
                self._vdl_path = cache_path.join("device_launcher")

    def _ensure_aemu(self):
        """Fetches and installs AEMU from CIPD."""
        with self.m.step.nest("ensure aemu"):
            with self.m.context(infra_steps=True):
                ensure_file = self.m.cipd.EnsureFile()
                ensure_file.add_package(
                    "fuchsia/third_party/aemu/${platform}", self._aemu_version_tag
                )
                cache_path = self.m.buildbucket.builder_cache_path.join("aemu")
                self.m.cipd.ensure(root=cache_path, ensure_file=ensure_file)
                self._aemu_dir = cache_path

    def create_device_proto(
        self,
        horizontal_resolution=480,
        vertical_resolution=800,
        vm_heap=192,
        ram=4096,
        cache=32,
        screen_density=240,
    ):
        """Generates virtual device textproto file used by VDL to configure AEMU."""
        device_spec_cache = self.m.buildbucket.builder_cache_path.join("device_spec")
        self.m.file.ensure_directory("init device spec cache at ", device_spec_cache)
        device_spec_location = device_spec_cache.join("virtual_device.textproto")
        self.m.file.write_text(
            name="generate %s" % device_spec_location,
            dest=device_spec_location,
            text_data=_DEVICE_SPEC_TEMPLATE.format(
                horizontal_resolution=horizontal_resolution,
                vertical_resolution=vertical_resolution,
                vm_heap=vm_heap,
                ram=ram,
                cache=cache,
                screen_density=screen_density,
            ),
        )
        self._device_proto_path = device_spec_location
        return device_spec_location

    @property
    def vdl_path(self):
        if not self._vdl_path:
            self._ensure_vdl()
        return self._vdl_path

    @property
    def aemu_dir(self):
        if not self._aemu_dir:
            self._ensure_aemu()
        return self._aemu_dir

    def set_aemu_cipd_tag(self, tag):
        """Changes the default aemu cipd package tag.

        Must be called before calling `aemu_dir`.
        """
        self._aemu_version_tag = tag

    def set_vdl_cipd_tag(self, tag):
        """Changes the default vdl cipd package tag.

        Must be called before calling `vdl_path`.
        """
        self._vdl_version_tag = tag

    @property
    def device_proto_path(self):
        assert self._device_proto_path
        return self._device_proto_path

    def get_image_paths(self, sdk_version):
        """Downloads and unpacks fuchsia image from GCS.

        Args:
            sdk_version: Fuchsia sdk version to fetch.
        Raises:
            StepFailure: When cannot find image files matching host architecture.
            StepFailure: When image files do not exist after download and unpack from GCS.
        """
        self.m.sdk.version = sdk_version
        return self.m.sdk.image_paths

    def get_package_paths(self, sdk_version):
        """Downloads and unpacks fuchsia packages from GCS.

        Args:
            sdk_version: Fuchsia sdk version to fetch.
        Raises:
            StepFailure: When cannot find package files matching host architecture.
            StepFailure: When package files do not exist after download and unpack from GCS.
        """
        self.m.sdk.version = sdk_version
        return self.m.sdk.package_paths

    def gen_ssh_files(self):
        """Generate ssh private-public key pairs.

        Raises:
            StepFailure: When ssh key paths do not contain valid files.
        """
        return self.m.ssh.ssh_paths
