# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api

from RECIPE_MODULES.fuchsia.utils import cached_property


class DpiAPI(recipe_api.RecipeApi):
    """APIs for running DPI operations."""

    def upload(
        self,
        step_name,
        repo_hostname,
        gcs_bucket,
        build_dir,
        manifest_path,
        access_token_path,
    ):
        """Uploads artifacts through DPI.

        Args:
            repo_hostname (str): The TUF repository used by this build.
            gcs_bucket (str): The staging area used by MOS.
            build_dir (Path): The build directory containing all the built
             artifacts. All the paths in manifest file are relative to this
             directory.
            manifest_path (Path): The manifest file. The example manifest file
             is shown in the next section.
            access_token_path (Path): The file containing the token used to upload
             to MOS. The subject of this credential also needs to have writer
             access to the GCS bucket provided.

        """
        args = [
            self._dpi_tool,
            "upload",
            manifest_path,
            access_token_path,
            "--build-dir",
            build_dir,
            "--repo-hostname",
            repo_hostname,
            "--gcs-bucket",
            gcs_bucket,
        ]
        return self._run(step_name, args)

    @cached_property
    def _dpi_tool(self):
        return self.m.ensure_tool("dpi", self.resource("tool_manifest.json"))

    def _run(self, step_name, args, **kwargs):
        return self.m.step(step_name, args, **kwargs)
