# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS

GCEM_CLIENT_CIPD_PATH = "fuchsia/gce_mediator/client/gcem_client"
GCEM_CLIENT_CIPD_REVISION = "g3-revision:gce-mediator-client_20210405_RC00"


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

    def create_image(
        self,
        gcem_host: str,
        gcem_cloud_project: str,
        image_manifest: Iterable[Mapping[str, Any]],
        swarming_task_id: str,
        gcs_bucket: str,
        namespace: str,
        timeout_secs: int = 5 * 60,
    ) -> None:
        """Uses a build's UEFI disk artifact to create a fuchsia image on google compute.

        Args:
            gcem_host (string): the GCE Mediator endpoint to use.
            gcem_cloud_project (string): the cloud project to create the image in.
            image_manifest (dict): Manifest of images in the GN graph.
            swarming_task_id (string): the orchestrator's swarming task.
            timeout_secs (int): the number of seconds to wait for GCE image creation.
            gcs_bucket (string): A GCS bucket containing a GCE disk image.
            namespace (string): The build ID or led run ID of the build that
                                created the disk image.
        """
        gcem_cli_path = self.m.cipd.ensure_tool(
            GCEM_CLIENT_CIPD_PATH,
            GCEM_CLIENT_CIPD_REVISION,
        )

        # The GCS path is initialized as an empty string. If it is not found, the
        # gcem_client tool below will catch the error, so we don't need another
        # check here.
        gcs_path = ""
        for image in image_manifest:
            if image["name"] == "uefi-disk":
                # The filename here must match the canonical GCE image name used
                # in artifactory here:
                # https://cs.opensource.google/fuchsia/fuchsia/+/main:tools/artifactory/images.go;l=22
                gcs_path = f"https://storage.googleapis.com/{gcs_bucket}/builds/{namespace}/images/{self.m.path.dirname(image['path'])}/disk.tar.gz"
                break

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

        self.m.step("create GCE image", cmd, timeout=timeout_secs)
