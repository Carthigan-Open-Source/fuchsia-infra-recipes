# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import attr
import os

from recipe_engine import recipe_api
from recipe_engine.config_types import Path

SDK_GCS_BUCKET = "fuchsia"

_SSH_CONFIG_TEMPLATE = """
Host *
  CheckHostIP no
  StrictHostKeyChecking no
  ForwardAgent no
  ForwardX11 no
  UserKnownHostsFile /dev/null
  User fuchsia
  IdentitiesOnly yes
  IdentityFile {identity}
  ServerAliveInterval 2
  ServerAliveCountMax 5
  ControlMaster auto
  ControlPersist 1m
  ControlPath /tmp/ssh-%r@%h:%p
  ConnectTimeout 5
"""


@attr.s
class ImageFilePaths(object):
    """Required files from fuchsia image to start FEMU."""

    # Recipe API, required
    api = attr.ib(type=recipe_api.RecipeApi, init=True)

    # Files from fuchsia image
    build_args = attr.ib(type=Path, default=None)
    kernel_file = attr.ib(type=Path, default=None)
    system_fvm = attr.ib(type=Path, default=None)
    zircona_authorized = attr.ib(type=Path, default=None)

    # Files for SSH
    ssh_config = attr.ib(type=Path, default=None)
    ssh_public_id = attr.ib(type=Path, default=None)

    def _exists(self, p):
        return p and self.api.path.exists(p)

    def exist(self):
        return all(
            [
                self._exists(self.build_args),
                self._exists(self.kernel_file),
                self._exists(self.system_fvm),
                self._exists(self.zircona_authorized),
                self._exists(self.ssh_config),
                self._exists(self.ssh_public_id),
            ]
        )


class SDKApi(recipe_api.RecipeApi):
    """Downloads Fuchsia SDK files required to start FEMU."""

    def __init__(self, *args, **kwargs):
        super(SDKApi, self).__init__(*args, **kwargs)
        self._image_paths = ImageFilePaths(api=self.m)
        self._version = None

    def _fetch_sdk(self):
        """Downloads Fuchsia SDK from GCS. Untar and set the path for zbi."""
        with self.m.step.nest("ensure image"):
            with self.m.context(infra_steps=True):
                # Validate Architecture
                arch = self._select_arch()
                if not arch:
                    raise self.m.step.StepFailure(
                        "Cannot find correct sdk tools. arch %s, bit %s"
                        % (self.m.platform.arch, self.m.platform.bits)
                    )

                # Ensure cache path has the correct permission
                cache_path = self.m.buildbucket.builder_cache_path.join(
                    self.version, "fuchsia_sdk"
                )
                self.m.file.ensure_directory("init fuchsia_sdk cache", cache_path)
                if not self.m.file.listdir(
                    name="check sdk cache content", source=cache_path, test_data=()
                ):
                    # Copy image to temp directory
                    sdk_file = "gn.tar.gz"
                    local_tmp_root = self.m.path.mkdtemp("fuchsia_sdk_tmp")
                    self.m.gsutil.download(
                        src_bucket=SDK_GCS_BUCKET,
                        src=self.m.path.join(
                            "development", self.version, "sdk", "${platform}", sdk_file
                        ),
                        dest=local_tmp_root,
                    )

                    # Extract sdk
                    self.m.tar.extract(
                        step_name="extract sdk gz",
                        path=self.m.path.join(local_tmp_root, sdk_file),
                        directory=cache_path,
                    )

                # Save tool path
                self.m.zbi.zbi_path = self.m.path.join(cache_path, "tools", arch, "zbi")

    def _fetch_image(self):
        """Downloads Fuchsia image from GCS. Untar and store the required paths for FEMU."""
        with self.m.step.nest("ensure image"):
            with self.m.context(infra_steps=True):
                # Validate Architecture
                image_to_download = self._select_image_to_download()
                if not image_to_download:
                    raise self.m.step.StepFailure(
                        "Cannot find correct image to download. arch %s, bit %s"
                        % (self.m.platform.arch, self.m.platform.bits)
                    )

                # Ensure cache path has the correct permission
                cache_path = self.m.buildbucket.builder_cache_path.join(
                    self.version, "fuchsia_image"
                )
                self.m.file.ensure_directory("init fuchsia_image cache", cache_path)

                if not self.m.file.listdir(
                    name="check image cache content", source=cache_path, test_data=()
                ):
                    # Copy image to temp directory
                    local_tmp_path = self.m.path.mkdtemp("fuchsia_image_tmp")
                    self.m.gsutil.download(
                        src_bucket=SDK_GCS_BUCKET,
                        src=self.m.path.join(
                            "development", self.version, "images", image_to_download
                        ),
                        dest=local_tmp_path,
                    )

                    # Extract image
                    self.m.tar.extract(
                        step_name="extract image tgz",
                        path=self.m.path.join(local_tmp_path, image_to_download),
                        directory=cache_path,
                    )

                # Generate SSH Keys
                (
                    host_key_path,
                    self._image_paths.ssh_public_id,
                    self._image_paths.ssh_config,
                ) = self._create_ssh_keys()

                # Assemble files required for FEMU
                for p in self.m.file.listdir(
                    name="set image files",
                    source=cache_path,
                    test_data=(
                        "buildargs.gn",
                        "qemu-kernel.kernel",
                        "zircon-a.zbi",
                        "zircon-r.zbi",
                        "storage-sparse.blk",
                        "storage-full.blk",
                    ),
                ):
                    base = self.m.path.basename(p)
                    if base == "buildargs.gn":
                        self._image_paths.build_args = p
                    elif base == "qemu-kernel.kernel":
                        self._image_paths.kernel_file = p
                    elif base == "storage-full.blk":
                        self._image_paths.system_fvm = p
                    elif base == "zircon-a.zbi":
                        self._authorize_zbi(
                            zbi_path=p, ssh_key_path=self._image_paths.ssh_public_id
                        )
                        self._image_paths.zircona_authorized = p

    def _create_ssh_keys(self, timeout_secs=10 * 60):
        """Generate private, public key-pairs for Host side and Device side ssh keys."""
        _ssh_cache_root = self.m.buildbucket.builder_cache_path.join("ssh")

        host_private_key_path = _ssh_cache_root.join("ssh_host_key")
        host_public_key_path = "%s.pub" % host_private_key_path

        id_private_key_path = _ssh_cache_root.join("id_ed25519")
        id_public_key_path = "%s.pub" % id_private_key_path

        ssh_config_path = _ssh_cache_root.join("ssh_config")

        if not self.m.file.listdir(
            name="check ssh cache content", source=_ssh_cache_root, test_data=()
        ):

            self.m.file.ensure_directory(
                "init ssh cache for host keys", host_private_key_path
            )
            self.m.step(
                "ssh-keygen host",
                [
                    "ssh-keygen",
                    "-t",
                    "ed25519",
                    "-h",
                    "-f",
                    host_private_key_path,
                    "-P",
                    "",
                    "-N",
                    "",
                ],
                infra_step=True,
                timeout=timeout_secs,
            )

            self.m.file.ensure_directory(
                "init ssh cache for id_ed25519 keys", id_private_key_path
            )
            self.m.step(
                "ssh-keygen device",
                [
                    "ssh-keygen",
                    "-t",
                    "ed25519",
                    "-f",
                    id_private_key_path,
                    "-P",
                    "",
                    "-N",
                    "",
                ],
                infra_step=True,
                timeout=timeout_secs,
            )

            self.m.file.ensure_directory(
                "init ssh cache for ssh config", ssh_config_path
            )
            self.m.file.write_text(
                name="generate ssh_config",
                dest=ssh_config_path,
                text_data=_SSH_CONFIG_TEMPLATE.format(identity=id_private_key_path),
            )

        return (host_public_key_path, id_public_key_path, ssh_config_path)

    def _authorize_zbi(self, zbi_path, ssh_key_path):
        """Use zbi tool to extend BootFS with SSH authorization key"""
        if not self.m.zbi.zbi_path:
            self._fetch_sdk()
        self.m.zbi.copy_and_extend(
            step_name="authorize zbi",
            input_image=zbi_path,
            output_image=zbi_path,
            manifest={"data/ssh/authorized_keys": ssh_key_path},
        )

    def _select_image_to_download(self):
        """Maps platform parameters to Image names."""
        if self.m.platform.arch is "arm" and self.m.platform.bits is 64:
            return "qemu-arm64.tgz"
        elif self.m.platform.arch is "intel" and self.m.platform.bits is 64:
            return "qemu-x64.tgz"
        return None

    def _select_arch(self):
        """Maps platform parameters to SDK names."""
        if self.m.platform.arch is "arm" and self.m.platform.bits is 64:
            return "arm64"
        elif self.m.platform.arch is "intel" and self.m.platform.bits is 64:
            return "x64"
        return None

    def get_latest_version(self):
        return self.m.gsutil(
            "cat", "gs://%s/%s/LATEST_LINUX" % (SDK_GCS_BUCKET, "development")
        )

    @property
    def version(self):
        return self._version

    @version.setter
    def version(self, value):
        self._version = value

    @property
    def image_paths(self):
        assert self.version
        self._fetch_image()
        return self._image_paths
