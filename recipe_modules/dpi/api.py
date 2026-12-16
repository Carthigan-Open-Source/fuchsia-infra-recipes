# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

from PB.recipe_modules.fuchsia.dpi.options import DPIUploadOptions

if TYPE_CHECKING:
    from . import DEPS

SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
]


class DpiAPI(recipe_api.RecipeApi):
    """APIs for running Decentralized Product Integration operations."""

    m: DEPS

    Options = DPIUploadOptions

    def fetch(
        self,
        step_name: str,
        artifact_lock: config_types.Path,
        out_dir: config_types.Path,
    ) -> step_data.StepData:
        """Fetches artifacts through DPI.

        Args:
            artifact_lock (Path): The artifact_lock.json path.
            out_dir (Path): The directory for output.
        """

        args = [
            self._dpi_tool,
            "fetch",
            artifact_lock,
            out_dir,
        ]
        return self._run(step_name, args)

    def upload(
        self,
        step_name: str,
        build_dir: config_types.Path,
        options: DPIUploadOptions,
    ) -> step_data.StepData:
        """Uploads artifacts through DPI.

        Args:
            build_dir (Path): The build directory containing all the built
             artifacts. All the paths in manifest file are relative to this
             directory.
            options (DPIUploadOptions): The upload options.
        """
        token = self.m.service_account.default().get_access_token(scopes=SCOPES)
        access_token_path = self.m.raw_io.input_text(token)

        args = [
            self._dpi_tool,
            "upload",
            build_dir / options.manifest_path,
            access_token_path,
            "--build-dir",
            build_dir,
            "--repo-hostname",
            options.repo_hostname,
            "--gcs-bucket",
            options.gcs_bucket,
        ]
        return self._run(step_name, args)

    @property
    def _dpi_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/tools/dpi",
        )

    def _run(
        self, step_name: str, args: list[Any], **kwargs: Any
    ) -> step_data.StepData:
        return self.m.step(step_name, args, **kwargs)
