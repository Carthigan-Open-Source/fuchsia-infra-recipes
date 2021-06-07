# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine import recipe_api


class ArchiveApi(recipe_api.RecipeApi):
    """API for archiving and accessing archived files in Isolate."""

    def upload(
        self, staging_dir, upload_paths=None, step_name=None, output_property=None
    ):
        """Returns the hash of the isolated tree created from the provided
        staging_dir.

        Args:
            staging_dir (Path): The root of the directory to upload.
            upload_paths (list(UploadPath)): A list of files under the staging_dir
                to upload if not uploading the entire directory.
            output_property (str): The name of the output property to set with
                the isolated hash.
        """
        isolated = self.m.isolated.isolated(staging_dir)
        upload_paths = upload_paths or [self.m.upload.DirectoryPath(staging_dir)]
        for path in upload_paths:
            path.add_to_package(isolated)

        if not output_property:
            return isolated.archive(step_name or "isolate")
        with self.m.step.nest(step_name or "isolated") as step:
            isolated_hash = isolated.archive("isolate")

            step.presentation.properties[output_property] = isolated_hash

            return isolated_hash

    def download(self, isolated_hash, output_dir, step_name=None):
        """Downloads the archive with the isolated_hash into output_dir."""
        self.m.isolated.download(
            step_name or "download",
            isolated_hash=isolated_hash,
            output_dir=output_dir,
        )
