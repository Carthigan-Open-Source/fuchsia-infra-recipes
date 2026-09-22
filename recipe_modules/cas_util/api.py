# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from recipe_engine import recipe_api

if TYPE_CHECKING:  # pragma: no cover
    from . import DEPS


class CasUtilApi(recipe_api.RecipeApi):
    """API for archiving and accessing archived files in RBE-CAS."""

    m: DEPS

    def upload(
        self,
        staging_dir,
        upload_paths=(),
        step_name=None,
        output_property=None,
        log_level="debug",
    ):
        """Returns the digest of the archived tree created from the provided
        staging_dir.

        Args:
            staging_dir (Path): The root of the directory to upload.
            upload_paths (list(Path)): A list of files under the staging_dir
                to upload if not uploading the entire directory.
            output_property (str): The name of the output property to set with
                the digest.
        """

        def do_upload(step_name):
            # TODO(https://fxbug.dev/495460099): Remove retries after the `cas`
            # CLI retries internally in a way that reduces the rate of upload
            # timeouts when load-balanced to slow CAS backends.
            return self.m.utils.retry(
                lambda: self.m.cas.archive(
                    step_name,
                    staging_dir,
                    *upload_paths,
                    # Debug logs are helpful for understanding the root cause of
                    # upload failures.
                    log_level=log_level,
                    # TODO(fxbug.dev/122153): Stop setting a timeout once CAS
                    # slowness is resolved and/or the CAS CLI sets shorter
                    # internal timeouts.
                    timeout=datetime.timedelta(minutes=15),
                ),
                max_attempts=2,
            )

        # TODO(fxbug.dev/62939): The two codepaths below mirror what was in
        # upload_isolated before the migration happened so that step names stay
        # the same. Combine the two paths once we confirm there are no
        # dependencies on the step names.
        if output_property:
            with self.m.step.nest(step_name or "cas") as pres:
                cas_digest = do_upload("archive")
                pres.properties[output_property] = cas_digest
        else:
            cas_digest = do_upload(step_name or "archive")
        return cas_digest

    def download(self, digest, output_dir, step_name=None, cas_instance=None):
        """Downloads the archive with the CAS digest into output_dir."""
        if not cas_instance:
            cas_instance = self.m.cas.instance
        with self.m.cas.with_instance(cas_instance):
            self.m.cas.download(
                step_name or "download", digest=digest, output_dir=output_dir
            )
