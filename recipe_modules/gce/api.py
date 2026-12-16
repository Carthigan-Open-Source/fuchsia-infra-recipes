# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS

GCEM_CLIENT_CIPD_PATH = "fuchsia/gce_mediator/client/gcem_client"
GCEM_CLIENT_CIPD_REVISION = "g3-revision:gce-mediator-client_20261030_RC00"


class GCEApi(recipe_api.RecipeApi):
    """API to create GCE Images and Instances via the GCE Mediator"""

    m: DEPS

    def _swarming_host(self) -> str:
        """Returns the swarming host this task is running on"""
        swarming_url_elems = self.m.buildbucket.backend_hostname.split(".")
        swarming_host = ""
        if swarming_url_elems:
            swarming_host = swarming_url_elems[0]
        return swarming_host

    def create_botanist_config(
        self,
        gcem_host: str,
        gcem_cloud_project: str,
        gcem_machine_shape: str,
        swarming_task_id: str,
        output_path: config_types.Path,
    ) -> None:
        """Creates the config used by GCE targets in botanist.

        See https://cs.opensource.google/fuchsia/fuchsia/+/main:tools/botanist/target/gce.go;l=146
        for the schema used.

        Args:
            gcem_host (string): the GCE Mediator endpoint to use.
            gcem_cloud_project (string): the cloud project to create the image in.
            gcem_machine_shape (string): the machine shape of the VM to create.
            swarming_task_id (string): the orchestrator's swarming task.
            output_path (path): the file to output the config to.
        """
        config = [
            {
                "type": "gce",
                "mediator_url": gcem_host,
                "build_id": swarming_task_id,
                "cloud_project": gcem_cloud_project,
                "swarming_server": self._swarming_host(),
                "machine_shape": gcem_machine_shape,
            },
        ]
        self.m.file.write_json(
            "write gce config",
            output_path,
            config,
            indent=2,
        )

    def prepare_uefi_disk(
        self,
        make_fuchsia_vol_path: config_types.Path,
        build_dir: config_types.Path,
        product_bundles: Sequence[MutableMapping[str, Any]],
        product_bundle_name: str | None,
        arch: str,
    ) -> None:
        """Creates a UEFI GPT disk image for a product bundle using make-fuchsia-vol.

        Passes `--no-dup-abr` so A/B/R GPT entries are preserved while duplicate
        B/R payloads are omitted to shrink the uploaded GCE disk archive, and
        retains `--resize` at 12 GB for the GCE `hyperdisk-balanced` minimum
        (>= 4 GiB) and fxfs headroom. Updates product_bundles in place and
        writes product_bundles.json so that artifactory uploads the disk image
        as disk.tar.gz.

        Args:
            make_fuchsia_vol_path (Path): Path to the make-fuchsia-vol host tool.
            build_dir (Path): The build output directory.
            product_bundles (list): Manifest of product bundles in the build.
            product_bundle_name (string): Name of the target product bundle.
            arch (string): Target CPU architecture (e.g. "x64", "arm64").
        """
        bundles_by_name = {pb.get("name"): pb for pb in product_bundles}
        target_pb = bundles_by_name.get(product_bundle_name) or bundles_by_name.get(
            f"core.{arch}"
        )
        if target_pb is None:  # pragma: no cover
            return

        rel_disk_path = f"{target_pb['path']}/disk.raw"
        disk_path = build_dir / rel_disk_path
        cmd = [
            make_fuchsia_vol_path,
            disk_path,
            "--arch",
            arch,
            "--fuchsia-build-dir",
            build_dir,
            "--product-bundle",
            build_dir / target_pb["path"],
            # Omit duplicate B/R payloads while keeping A/B/R GPT entries, and
            # preserve the 12 GB disk size (>= 4 GiB hyperdisk-balanced floor
            # plus fxfs headroom).
            "--no-dup-abr",
            "--resize",
            str(12 * 1000 * 1000 * 1000),
        ]
        self.m.step("create UEFI disk image", cmd)
        self.m.path.mock_add_paths(disk_path)
        target_pb["uefi_disk_path"] = rel_disk_path
        self.m.file.write_json(
            "update product_bundles.json with uefi_disk_path",
            build_dir / "product_bundles.json",
            product_bundles,
            indent=2,
        )

    def uefi_disk_destination(
        self,
        build_dir: config_types.Path,
        product_bundles: Iterable[Mapping[str, Any]],
        namespace: str,
    ) -> str | None:
        """Returns the GCS destination path for the build's UEFI disk archive.

        Args:
            build_dir (Path): The build output directory.
            product_bundles (list): Manifest of product bundles in the build.
            namespace (string): The build ID or led run ID namespace.

        Returns:
            The GCS object path relative to the bucket root
            (`builds/<namespace>/product_bundles/<pb.name>/disk.tar.gz`), or
            None if no product bundle has an existing UEFI disk image.
        """
        for pb in product_bundles:
            uefi_disk_path = pb.get("uefi_disk_path")
            if uefi_disk_path and self.m.path.exists(build_dir / uefi_disk_path):
                # The filename here must match the canonical GCE image name used
                # in artifactory here:
                # https://cs.opensource.google/fuchsia/fuchsia/+/main:tools/artifactory/product_bundle2.go;l=73
                return f"builds/{namespace}/product_bundles/{pb['name']}/disk.tar.gz"
        return None

    def create_image(
        self,
        gcem_host: str,
        gcem_cloud_project: str,
        build_dir: config_types.Path,
        product_bundles: Iterable[Mapping[str, Any]],
        swarming_task_id: str,
        gcs_bucket: str,
        namespace: str,
        arch: str = "",
        timeout_secs: int = 5 * 60,
    ) -> None:
        """Uses a build's UEFI disk artifact to create a fuchsia image on google compute.

        Args:
            gcem_host (string): the GCE Mediator endpoint to use.
            gcem_cloud_project (string): the cloud project to create the image in.
            build_dir (Path): the build output directory.
            product_bundles (list): Manifest of product bundles in the build.
            swarming_task_id (string): the orchestrator's swarming task.
            gcs_bucket (string): A GCS bucket containing a GCE disk image.
            namespace (string): The build ID or led run ID of the build that
                                created the disk image.
            arch (string): Target CPU architecture for the GCE image (e.g. "x64", "arm64").
            timeout_secs (int): the number of seconds to wait for GCE image creation.
        """
        gcem_cli_path = self.m.cipd.ensure_tool(
            GCEM_CLIENT_CIPD_PATH,
            GCEM_CLIENT_CIPD_REVISION,
        )

        # The GCS path is initialized as an empty string. If it is not found, the
        # gcem_client tool below will catch the error, so we don't need another
        # check here.
        gcs_path = ""
        disk_destination = self.uefi_disk_destination(
            build_dir, product_bundles, namespace
        )
        if disk_destination:
            gcs_path = f"https://storage.googleapis.com/{gcs_bucket}/{disk_destination}"

        cmd = [
            gcem_cli_path,
            "create-image",
            "-host",
            gcem_host,
            "-project",
            gcem_cloud_project,
            "-swarming-host",
            self._swarming_host(),
            "-build-id",
            swarming_task_id,
            "-gcs-path",
            gcs_path,
        ]
        if arch:
            cmd.extend(["-arch", arch])

        self.m.step("create GCE image", cmd, timeout=timeout_secs)
