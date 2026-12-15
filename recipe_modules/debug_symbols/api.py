# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import datetime
from collections.abc import Iterable
from typing import TYPE_CHECKING

from recipe_engine import config_types, recipe_api

if TYPE_CHECKING:
    from . import DEPS


class DebugSymbolsApi(recipe_api.RecipeApi):
    """APIs for fetching and uploading debug symbols."""

    m: DEPS

    FETCH_TIMEOUT = datetime.timedelta(minutes=30)
    UPLOAD_TIMEOUT = datetime.timedelta(minutes=30)

    def fetch_and_upload(
        self, packages: Iterable[str], version: str, buckets: Iterable[str]
    ) -> list[config_types.Path]:
        """Fetch CIPD debug symbol packages at a common version, and upload
        debug symbols to GCS.

        Args:
          packages (seq(str)): CIPD packages containing debug symbols to upload.
          version (str): CIPD version common to packages.
          buckets (seq(str)): GCS buckets to upload
            debug symbols to.

        Returns:
          list(Path): Paths to .build_id directories.
        """
        ensure_file = self.m.cipd.EnsureFile()
        base_dir = self.m.path.mkdtemp("debug_symbols")
        build_id_dirs = []
        for package in packages:
            # Give each package a namespace to avoid tarball filename collisions.
            ensure_file.add_package(package, version, subdir=package)
            build_id_dirs.append(base_dir / package)
        with self.m.time.timeout(self.FETCH_TIMEOUT):
            self.m.cipd.ensure(base_dir, ensure_file)
        self.upload(
            step_name="upload debug symbols",
            build_id_dirs=build_id_dirs,
            buckets=buckets,
        )
        return build_id_dirs

    def upload(
        self,
        step_name: str,
        build_id_dirs: Iterable[config_types.Path],
        buckets: Iterable[str],
    ) -> None:
        """Walk a list of .build-id dirs and upload found debug symbols to GCS.

        Args:
          step_name (str): The name of the step produced.
          build_id_dirs (seq(Path)): Paths to .build-id dirs.
          buckets (seq(str)): GCS buckets to upload debug symbols to.
        """
        with self.m.step.nest(step_name):
            for bucket in buckets:
                with self.m.time.timeout(self.UPLOAD_TIMEOUT):
                    args = [self._debugsyms_tool, "upload", "-bucket", bucket]
                    args.extend(build_id_dirs)
                    self.m.step(bucket, args)

    @property
    def _debugsyms_tool(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/tools/debugsyms/${platform}",
        )
