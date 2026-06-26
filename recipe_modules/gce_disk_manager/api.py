# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from __future__ import annotations

from collections.abc import Sequence

from recipe_engine import recipe_api


class GCEDiskManager(recipe_api.RecipeApi):
    """Module for interacting with GCEDiskManager"""

    @property
    def MOUNT_PATH(self):
        return self.m.path.cast_to_path(
            self.m.path.join("/", "mnt", "shared-cache")
        )  # pragma: no cover

    @property
    def PD_SSD_CACHE_DIR(self):
        return self.m.path.cast_to_path(
            self.m.path.join(self.MOUNT_PATH, "cache")
        )  # pragma: no cover

    @property
    def _gce_disk_manager_executable(self):
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/gce_disk_manager/${platform}",
        )

    def mount_shared_cache(
        self,
        step_name: str,
        builder_name: str,
    ):
        with self.m.step.nest(step_name):
            cmd = [
                self._gce_disk_manager_executable,
                "mount-cache",
                "--builder-name",
                builder_name,
            ]
            self.m.step(
                "create shared cache directory",
                cmd=["mkdir", "-p", self.PD_SSD_CACHE_DIR],
            )
            return self.m.step("mount cache directory", cmd=cmd)

    def create_cache_entry(
        self,
        step_name: str,
        builder_name: str,
    ):
        cmd = [
            self._gce_disk_manager_executable,
            "create-cache-entry",
            "--builder-name",
            builder_name,
        ]
        return self.m.step(step_name, cmd)

    def cleanup_shared_cache(self, step_name: str):
        cmd = [self._gce_disk_manager_executable, "cleanup"]
        return self.m.step(
            step_name,
            cmd,
        )

    def delete_old_cache_entries(
        self,
        step_name: str,
        projects: Sequence[str] | None = None,
        zones: Sequence[str] | None = None,
        builder_name: str | None = None,
    ):
        cmd = [
            self._gce_disk_manager_executable,
            "delete-old-cache-entries",
        ]
        if projects:
            cmd += ["--projects", ",".join(projects)]
        if zones:
            cmd += ["--zones", ",".join(zones)]
        if builder_name:
            cmd += ["--builder-name", builder_name]
        return self.m.step(step_name, cmd)
