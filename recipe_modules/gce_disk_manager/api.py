# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:
    from . import DEPS

DEFAULT_SNAPSHOTS_PER_DISK: int = 6
DEFAULT_SOURCE_DISKS: int = 2
DEFAULT_MAX_ATTEMPTS: int = 3

# Candidate GCP zones where Fuchsia shared cache builders and snapshots reside.
# Scoping get-valid-snapshot-zones to these zones avoids global AggregatedList
# RPCs across all GCP regions and allows individual zone errors to be tolerated.
DEFAULT_SNAPSHOT_ZONES: tuple[str, ...] = (
    "us-central1-a",
    "us-central1-b",
    "us-central1-c",
    "us-east1-b",
    "us-east1-c",
    "us-east1-d",
    "us-west1-a",
    "us-west1-b",
    "us-west1-c",
)

# Step timeouts in seconds for GCE operations based on ~2x p99 latency rounded
# up to the nearest 30 seconds.
DEFAULT_MOUNT_TIMEOUT_SECS: int = 600
DEFAULT_CLEANUP_TIMEOUT_SECS: int = 60
DEFAULT_CREATE_TIMEOUT_SECS: int = 450
DEFAULT_DELETE_TIMEOUT_SECS: int = 30
DEFAULT_GET_ZONES_TIMEOUT_SECS: int = 60
DEFAULT_WARMUP_TIMEOUT_SECS: int = 30
DEFAULT_SWEEP_ORPHANS_TIMEOUT_SECS: int = 300


class GCEDiskManager(recipe_api.RecipeApi):
    """Module for interacting with GCEDiskManager"""

    m: DEPS

    @property
    def MOUNT_PATH(self) -> config_types.Path:
        return self.m.path.cast_to_path(
            self.m.path.join("/", "mnt", "shared-cache")
        )  # pragma: no cover

    @property
    def PD_SSD_CACHE_DIR(self) -> config_types.Path:
        return self.m.path.cast_to_path(
            self.m.path.join(self.MOUNT_PATH, "cache")
        )  # pragma: no cover

    def mount_shared_cache(
        self,
        step_name: str,
        builder_name: str,
        cache_key: str | None = None,
        max_retained_generations: int | None = 2,
        timeout: int | None = None,
    ) -> None:
        if timeout is None:
            timeout = DEFAULT_MOUNT_TIMEOUT_SECS
        with self.m.step.nest(step_name), self.m.context(infra_steps=True):
            # Clean up any leftover disks from previous cancelled/crashed builds first!
            try:
                self.cleanup_shared_cache("cleanup leftover shared cache")
            except recipe_api.StepFailure as f:
                f.result.presentation.status = self.m.step.WARNING
            self.m.file.ensure_directory(
                "create shared cache directory",
                self.PD_SSD_CACHE_DIR,
            )
            args = [
                "mount-cache",
                "--builder-name",
                builder_name,
            ]
            if cache_key:
                args.extend(["--cache-key", cache_key])
            if max_retained_generations is not None:
                args.extend(
                    ["--max-retained-generations", str(max_retained_generations)]
                )
            try:
                self._run("mount cache directory", args, timeout=timeout)
            except recipe_api.StepFailure as f:
                if self.m.buildbucket_util.is_tryjob:
                    raise
                f.result.presentation.status = self.m.step.WARNING
                try:
                    self.cleanup_shared_cache("cleanup failed shared cache mount")
                except recipe_api.StepFailure as cleanup_err:
                    cleanup_err.result.presentation.status = self.m.step.WARNING
                # Pass a non-existent cache key ("clean") so mount-cache matches
                # zero existing snapshots and provisions a blank shared cache disk.
                self._run(
                    "mount clean cache directory",
                    [
                        "mount-cache",
                        "--builder-name",
                        builder_name,
                        "--cache-key",
                        "clean",
                    ],
                    timeout=timeout,
                )
            # This brings down the time needed for the checkout step when using the
            # shared cache infrastructure by loading critical data structures into
            # RAM. This prevents the slower networked disk from being the bottleneck
            # for IO operations. This must be done before the checkout step, otherwise
            # we will not see the benefit.
            with self.m.step.nest("warm up RAM for checkout step"):
                jiri_root_path = self.PD_SSD_CACHE_DIR / ".jiri_root"
                integration_git_path = self.PD_SSD_CACHE_DIR / "integration" / ".git"
                if self.m.path.exists(jiri_root_path) and self.m.path.exists(
                    integration_git_path
                ):
                    # Read from jiri root and integration/.git
                    self.m.step(
                        "read from jiri root and integration/.git",
                        cmd=[
                            "tar",
                            "-cf",
                            "/dev/null",
                            str(jiri_root_path),
                            str(integration_git_path),
                        ],
                        infra_step=True,
                        timeout=DEFAULT_WARMUP_TIMEOUT_SECS,
                    )

    def save_cache_entry(
        self,
        step_name: str,
        builder_name: str,
        cache_key: str | None = None,
        snapshots_per_disk: int | None = None,
        source_disks: int | None = None,
    ) -> None:
        if self.m.buildbucket_util.is_tryjob:
            return
        with self.m.step.nest(step_name) as presentation:
            try:
                self.create_cache_entry(
                    "create cache entry",
                    builder_name,
                    snapshots_per_disk=snapshots_per_disk,
                    source_disks=source_disks,
                    cache_key=cache_key,
                )
                self.delete_old_cache_entries(
                    "delete old cache entries",
                    builder_name=builder_name,
                    cache_key=cache_key,
                )
            except recipe_api.StepFailure:
                presentation.status = self.m.step.WARNING

    def create_cache_entry(
        self,
        step_name: str,
        builder_name: str,
        snapshots_per_disk: int | None = None,
        source_disks: int | None = None,
        cache_key: str | None = None,
        timeout: int | None = None,
    ) -> step_data.StepData:
        if not snapshots_per_disk:
            snapshots_per_disk = DEFAULT_SNAPSHOTS_PER_DISK
        if not source_disks:
            source_disks = DEFAULT_SOURCE_DISKS
        if timeout is None:
            timeout = DEFAULT_CREATE_TIMEOUT_SECS
        args = [
            "create-cache-entry",
            "--builder-name",
            builder_name,
            "--snapshots-per-disk",
            str(snapshots_per_disk),
            "--source-disks",
            str(source_disks),
        ]
        if cache_key:
            args.extend(["--cache-key", cache_key])
        return self._run(step_name, args, timeout=timeout)

    def cleanup_shared_cache(
        self,
        step_name: str,
        timeout: int | None = None,
    ) -> step_data.StepData:
        if timeout is None:
            timeout = DEFAULT_CLEANUP_TIMEOUT_SECS
        return self._run(step_name, ["cleanup"], timeout=timeout)

    def delete_old_cache_entries(
        self,
        step_name: str,
        projects: Sequence[str] | None = None,
        zones: Sequence[str] | None = None,
        builder_name: str | None = None,
        cache_key: str | None = None,
        max_retained_generations: int | None = 2,
        timeout: int | None = None,
    ) -> step_data.StepData:
        if timeout is None:
            timeout = DEFAULT_DELETE_TIMEOUT_SECS
        args = ["delete-old-cache-entries"]
        if projects:
            args += ["--projects", ",".join(projects)]
        if zones:
            args += ["--zones", ",".join(zones)]
        if builder_name:
            args += ["--builder-name", builder_name]
        if cache_key:
            args += ["--cache-key", cache_key]
        if max_retained_generations is not None:
            args += ["--max-retained-generations", str(max_retained_generations)]
        return self._run(step_name, args, timeout=timeout)

    def get_valid_snapshot_zones(
        self,
        step_name: str,
        builder_name: str,
        cache_key: str | None = None,
        zones: Sequence[str] | None = DEFAULT_SNAPSHOT_ZONES,
        timeout: int | None = None,
    ) -> list[str]:
        if timeout is None:
            timeout = DEFAULT_GET_ZONES_TIMEOUT_SECS
        args = [
            "get-valid-snapshot-zones",
            "--builder-name",
            builder_name,
            "-log-level",
            "info",
        ]
        if cache_key:
            args.extend(["--cache-key", cache_key])
        if zones:
            args.extend(["--zones", ",".join(zones)])
        step_result = self.m.utils.retry(
            self._run,
            max_attempts=DEFAULT_MAX_ATTEMPTS,
            args=(step_name, args),
            kwargs={
                "timeout": timeout,
                "stdout": self.m.raw_io.output_text(add_output_log=True, name="stdout"),
                "stderr": self.m.raw_io.output_text(add_output_log=True, name="stderr"),
                "step_test_data": lambda: self.m.raw_io.test_api.stream_output_text(
                    "us-central1-b\n", name="stdout"
                ),
            },
        )
        zones_str = step_result.stdout.strip() if step_result.stdout else ""
        if not zones_str:
            step_result.presentation.step_text = "No valid snapshot zones found"
            return []
        valid_zones = [z.strip() for z in zones_str.split(",") if z.strip()]
        step_result.presentation.step_text = f"Valid zones: {', '.join(valid_zones)}"
        return valid_zones

    def sweep_orphaned_cache_disks(
        self,
        step_name: str,
        projects: Sequence[str] | None = None,
        zones: Sequence[str] | None = None,
        orphan_grace_period: str | None = None,
        timeout: int = DEFAULT_SWEEP_ORPHANS_TIMEOUT_SECS,
    ) -> step_data.StepData:
        """Sweeps orphaned GCE cache disks across specified projects and zones."""
        args: list[str] = [
            "sweep-orphaned-cache-disks",
            "-log-level",
            "info",
        ]
        if projects:
            args.extend(["--projects", ",".join(projects)])
        if zones:
            args.extend(["--zones", ",".join(zones)])
        if orphan_grace_period:
            args.extend(["--orphan-grace-period", orphan_grace_period])
        return self._run(step_name, args, timeout=timeout)

    def _run(
        self, step_name: str, args: list[Any], **kwargs: Any
    ) -> step_data.StepData:
        kwargs.setdefault("infra_step", True)
        exe = self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "fuchsia/infra/gce_disk_manager/${platform}",
        )
        return self.m.step(step_name, [exe] + args, **kwargs)
