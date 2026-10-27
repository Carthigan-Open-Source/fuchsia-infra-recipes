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

# Sticky disk reuse TTLs:
# - DEFAULT_STICKY_IDLE_TTL_SECS (3 hours): If a bot has been idle for >3 hours
#   since its last build, mount a fresh CI snapshot instead of catching up 3+ hours
#   of JIRI_HEAD commits.
# - DEFAULT_STICKY_MAX_LIFETIME_SECS (24 hours): Periodically refresh from a clean
#   CI snapshot once every 24 hours so orphaned CL build artifacts do not accumulate
#   indefinitely in out/not-default.
DEFAULT_STICKY_IDLE_TTL_SECS: int = 3 * 3600
DEFAULT_STICKY_MAX_LIFETIME_SECS: int = 24 * 3600


class GCEDiskManager(recipe_api.RecipeApi):
    """Module for interacting with GCEDiskManager"""

    m: DEPS

    STICKY_METADATA_FILENAME: str = ".sticky_metadata.json"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._sticky_mounted_at: int | None = None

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

    @property
    def sticky_metadata_path(self) -> config_types.Path:
        return self.m.path.cast_to_path(
            self.m.path.join(self.MOUNT_PATH, self.STICKY_METADATA_FILENAME)
        )  # pragma: no cover

    @property
    def swarming_cache_dir(self) -> config_types.Path:
        return self.m.path.cache_dir / "shared_cache"

    @property
    def swarming_cache_marker_path(self) -> config_types.Path:
        return self.swarming_cache_dir / self.STICKY_METADATA_FILENAME

    def is_shared_cache_mounted(self) -> bool:
        """Returns True if MOUNT_PATH (/mnt/shared-cache) is currently mounted."""
        try:
            res = self.m.step(
                "check if shared cache is mounted",
                ["grep", "-qs", f"{self.MOUNT_PATH} ", "/proc/mounts"],
                infra_step=True,
                ok_ret=(0, 1),
            )
            return res.retcode == 0
        except recipe_api.StepFailure as f:  # pragma: no cover
            f.result.presentation.status = self.m.step.WARNING
            return False
        except Exception:  # pragma: no cover
            return False

    def check_sticky_cache(
        self,
        builder_name: str,
        cache_key: str | None = None,
        idle_ttl_secs: int = DEFAULT_STICKY_IDLE_TTL_SECS,
        max_lifetime_secs: int = DEFAULT_STICKY_MAX_LIFETIME_SECS,
    ) -> bool:
        """Checks if an existing shared cache disk can be reused for this build."""
        self._sticky_mounted_at = None
        with self.m.step.nest("check sticky cache reuse") as presentation:
            if not self.is_shared_cache_mounted():
                presentation.step_text = "Shared cache disk is not mounted"
                return False

            if not self.m.path.exists(self.sticky_metadata_path):
                presentation.step_text = "No sticky metadata found on cache disk"
                return False

            try:
                metadata_str = self.m.file.read_text(
                    "read sticky metadata",
                    self.sticky_metadata_path,
                    test_data=(
                        '{"builder": "test", "cache_key": "test", '
                        '"status": "SUCCESS", "timestamp": 1337000000, '
                        '"mounted_at": 1337000000}'
                    ),
                )
                metadata = self.m.json.loads(metadata_str)
            except recipe_api.StepFailure as f:
                f.result.presentation.status = self.m.step.WARNING
                presentation.status = self.m.step.WARNING
                presentation.step_text = f"Failed to read sticky metadata: {f}"
                return False
            except Exception as e:
                presentation.status = self.m.step.WARNING
                presentation.step_text = f"Failed to parse sticky metadata: {e}"
                return False

            expected_key = cache_key or builder_name
            actual_key = metadata.get("cache_key") or metadata.get("builder")
            actual_status = metadata.get("status")

            if actual_status != "SUCCESS":
                presentation.step_text = (
                    f"Previous build status was {actual_status} (expected SUCCESS)"
                )
                return False

            if actual_key != expected_key:
                presentation.step_text = (
                    f"Cache key mismatch: found {actual_key}, expected {expected_key}"
                )
                return False

            last_build_ts = metadata.get("timestamp")
            mounted_at = metadata.get("mounted_at")
            if (
                isinstance(last_build_ts, bool)
                or not isinstance(last_build_ts, (int, float))
                or last_build_ts <= 0
                or isinstance(mounted_at, bool)
                or not isinstance(mounted_at, (int, float))
                or mounted_at <= 0
            ):
                presentation.step_text = (
                    f"Invalid or missing timestamps in sticky metadata: "
                    f"timestamp={last_build_ts}, mounted_at={mounted_at}"
                )
                return False

            now = int(self.m.time.time())
            if idle_ttl_secs > 0:
                idle_age = now - int(last_build_ts)
                if idle_age > idle_ttl_secs:
                    presentation.step_text = (
                        f"Sticky cache idle TTL expired: idle for {idle_age}s "
                        f"(max {idle_ttl_secs}s)"
                    )
                    return False

            if max_lifetime_secs > 0:
                lifetime_age = now - int(mounted_at)
                if lifetime_age > max_lifetime_secs:
                    presentation.step_text = (
                        f"Sticky cache max lifetime expired: mounted {lifetime_age}s ago "
                        f"(max {max_lifetime_secs}s)"
                    )
                    return False

            resolved_mounted_at = int(mounted_at)
            in_progress_metadata = {
                "builder": builder_name,
                "cache_key": expected_key,
                "build_id": str(self.m.buildbucket.build.id),
                "status": "IN_PROGRESS",
                "timestamp": now,
                "mounted_at": resolved_mounted_at,
            }
            try:
                self.m.file.write_json(
                    "mark sticky disk in progress",
                    self.sticky_metadata_path,
                    in_progress_metadata,
                )
            except recipe_api.StepFailure as f:
                f.result.presentation.status = self.m.step.WARNING
                presentation.status = self.m.step.WARNING
                presentation.step_text = (
                    f"Sticky disk is not writable, falling back to cold mount: {f}"
                )
                return False

            self._sticky_mounted_at = resolved_mounted_at
            prev_build_id = metadata.get("build_id", "unknown")
            presentation.step_text = (
                f"Sticky cache hit! Reusing warm disk from build {prev_build_id}"
            )
            presentation.properties["sticky_cache_hit"] = True
            presentation.properties["prev_build_id"] = prev_build_id
            return True

    def record_sticky_metadata(
        self,
        builder_name: str,
        cache_key: str | None = None,
        status: str = "SUCCESS",
    ) -> None:
        """Records metadata on the shared cache disk marking it clean for reuse."""
        if not self.m.buildbucket_util.is_tryjob:
            return
        now = int(self.m.time.time())
        mounted_at = self._sticky_mounted_at or now
        metadata = {
            "builder": builder_name,
            "cache_key": cache_key or builder_name,
            "build_id": str(self.m.buildbucket.build.id),
            "status": status,
            "timestamp": now,
            "mounted_at": mounted_at,
        }
        with self.m.step.nest("record sticky shared cache metadata") as presentation:
            try:
                self.m.file.write_json(
                    "write disk metadata",
                    self.sticky_metadata_path,
                    metadata,
                )
                self.m.file.ensure_directory(
                    "ensure swarming shared_cache dir",
                    self.swarming_cache_dir,
                )
                self.m.file.write_json(
                    "write swarming cache marker",
                    self.swarming_cache_marker_path,
                    metadata,
                )
            except recipe_api.StepFailure as f:
                f.result.presentation.status = self.m.step.WARNING
                presentation.status = self.m.step.WARNING

    def clear_sticky_metadata(self) -> None:
        """Removes sticky metadata from disk and Swarming cache so failed builds un-advertise the cache."""
        if not self.m.buildbucket_util.is_tryjob:
            return
        try:
            self.m.file.remove(
                "remove disk sticky metadata",
                self.sticky_metadata_path,
            )
        except recipe_api.StepFailure as f:
            f.result.presentation.status = self.m.step.WARNING
        try:
            self.m.file.rmcontents(
                "clear swarming shared_cache marker",
                self.swarming_cache_dir,
            )
        except recipe_api.StepFailure as f:
            f.result.presentation.status = self.m.step.WARNING

    def mount_shared_cache(
        self,
        step_name: str,
        builder_name: str,
        cache_key: str | None = None,
        max_retained_generations: int | None = 2,
        timeout: int | None = None,
        allow_sticky_reuse: bool | None = None,
    ) -> bool:
        if timeout is None:
            timeout = DEFAULT_MOUNT_TIMEOUT_SECS
        if allow_sticky_reuse is None:
            allow_sticky_reuse = self.m.buildbucket_util.is_tryjob
        with (
            self.m.step.nest(step_name) as presentation,
            self.m.context(infra_steps=True),
        ):
            if allow_sticky_reuse and self.check_sticky_cache(
                builder_name, cache_key=cache_key
            ):
                presentation.step_text = "Reusing warm sticky shared cache disk"
                presentation.properties["cache_status"] = "sticky_hit"
                return True

            self._sticky_mounted_at = int(self.m.time.time())
            presentation.properties["cache_status"] = "cold_mount"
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
            return False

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
