# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Sequence
from typing import TYPE_CHECKING

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS


class CasUtilApi(recipe_api.RecipeApi):
    """API for archiving and accessing archived files in RBE-CAS."""

    m: DEPS

    def ensure(self) -> config_types.Path:
        """Pre-installs the cas CLI tool so concurrent calls don't race."""
        # recipe_engine's cas._version lazily reads infra.sha1 without a lock,
        # and cipd.ensure_tool runs in the first caller's step context/deadline.
        return self.m.cipd.ensure_tool(
            "infra/tools/luci/cas/${platform}",
            self.m.cas._version,  # pylint: disable=protected-access
        )

    def upload(
        self,
        staging_dir: config_types.Path,
        upload_paths: Sequence[config_types.Path] = (),
        step_name: str | None = None,
        output_property: str | None = None,
        log_level: str = "debug",
    ) -> str:
        """Returns the digest of the archived tree created from the provided
        staging_dir.

        Args:
            staging_dir (Path): The root of the directory to upload.
            upload_paths (list(Path)): A list of files under the staging_dir
                to upload if not uploading the entire directory.
            output_property (str): The name of the output property to set with
                the digest.
        """

        def do_upload(step_name: str) -> str:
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

    def download(
        self,
        digest: str,
        output_dir: config_types.Path,
        step_name: str | None = None,
        cas_instance: str | None = None,
    ) -> None:
        """Downloads the archive with the CAS digest into output_dir."""
        if not cas_instance:
            cas_instance = self.m.cas.instance
        with self.m.cas.with_instance(cas_instance):
            self.m.cas.download(
                step_name or "download", digest=digest, output_dir=output_dir
            )
