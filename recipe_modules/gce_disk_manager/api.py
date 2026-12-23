# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

from recipe_engine import config_types, recipe_api, step_data

if TYPE_CHECKING:  # pragma: no cover
    from RECIPE_MODULES.recipe_engine import raw_io as raw_io_module

    from . import DEPS

DEFAULT_SNAPSHOTS_PER_DISK: int = 6
DEFAULT_SOURCE_DISKS: int = 2
DEFAULT_MAX_ATTEMPTS: int = 3
CLEAN_MOUNT_RETRY_BACKOFF_SECS: tuple[int, ...] = (5, 15)

# Candidate GCP zones where Fuchsia shared cache builders and snapshots reside.
# Restricted to the 6 primary zones in us-central1 and us-east1 where the C3/C3D
# shared-cache compiler fleet is deployed.
# Scoping get-valid-snapshot-zones to these zones avoids global AggregatedList
# RPCs across all GCP regions and allows individual zone errors to be tolerated.
DEFAULT_SNAPSHOT_ZONES: tuple[str, ...] = (
    "us-central1-a",
    "us-central1-b",
    "us-central1-c",
    "us-east1-b",
    "us-east1-c",
    "us-east1-d",
)

# Step timeouts in seconds for GCE operations based on ~2x p99 latency rounded
# up to the nearest 30 seconds.
DEFAULT_MOUNT_TIMEOUT_SECS: int = 600
DEFAULT_CLEAN_MOUNT_TIMEOUT_SECS: int = 180
DEFAULT_CLEANUP_TIMEOUT_SECS: int = 60
DEFAULT_CREATE_TIMEOUT_SECS: int = 450
DEFAULT_DELETE_TIMEOUT_SECS: int = 30
DEFAULT_GET_ZONES_TIMEOUT_SECS: int = 60
DEFAULT_WARMUP_TIMEOUT_SECS: int = 30
DEFAULT_SWEEP_ORPHANS_TIMEOUT_SECS: int = 300

# Sticky disk reuse TTLs and multi-disk pool configuration:
# - DEFAULT_STICKY_IDLE_TTL_SECS (12 hours): If a disk has been idle for >12 hours
#   since its last build, mount a fresh CI snapshot instead of catching up 12+ hours
#   of JIRI_HEAD commits.
# - DEFAULT_STICKY_MAX_LIFETIME_SECS (24 hours): Periodically refresh from a clean
#   CI snapshot once every 24 hours so orphaned CL build artifacts do not accumulate
#   indefinitely in out/not-default.
# - DEFAULT_MAX_ATTACHED_CACHE_DISKS (3): Maximum number of warm shared-cache disks
#   kept attached to a single GCE VM across distinct cache_keys before evicting the
#   least-recently-used (LRU) disk.
DEFAULT_STICKY_IDLE_TTL_SECS: int = 12 * 3600
DEFAULT_STICKY_MAX_LIFETIME_SECS: int = 24 * 3600
DEFAULT_MAX_ATTACHED_CACHE_DISKS: int = 3
# Commit-distance freshness bounds when integration_revision is recorded:
# - DEFAULT_STICKY_MAX_COMMIT_DISTANCE (50): Reuse sticky disks within 50
#   integration commits regardless of weekend/night idle time, while refreshing
#   sooner during heavy weekday bursts.
# - DEFAULT_STICKY_COMMIT_DISTANCE_MAX_LIFETIME_SECS (72 hours): Loose backstop
#   so long-lived disks still rotate periodically.
DEFAULT_STICKY_MAX_COMMIT_DISTANCE: int = 50
DEFAULT_STICKY_COMMIT_DISTANCE_MAX_LIFETIME_SECS: int = 72 * 3600
# Minimum free space (in GiB) required on /mnt/shared-cache after a build to
# keep advertising a sticky disk for reuse. Prevents incremental bloat on large
# builders (e.g., coverage) from hitting ENOSPC mid-ninja on subsequent hits.
DEFAULT_STICKY_MIN_FREE_GB: int = 250

MOUNT_DISK_BIN: str = "/usr/local/cipd/shared_cache/linux-amd64/mount_disk"


class GCEDiskManager(recipe_api.RecipeApi):
    """Module for interacting with GCEDiskManager"""

    m: DEPS

    STICKY_METADATA_FILENAME: str = ".sticky_metadata.json"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._sticky_mounted_at: int | None = None
        self._active_disk_name: str | None = None
        self._preserved_disk: bool = False
        self._cache_type: str | None = None

    @property
    def cache_type(self) -> str | None:
        """Classification of the active cache disk."""
        return self._cache_type

    @property
    def default_snapshot_zones(self) -> tuple[str, ...]:
        return DEFAULT_SNAPSHOT_ZONES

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

    def get_disk_by_id_path(self, disk_name: str) -> config_types.Path:
        return self.m.path.cast_to_path(f"/dev/disk/by-id/google-{disk_name}")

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
            if f.result is not None:
                f.result.presentation.status = self.m.step.WARNING
            return False
        except Exception:  # pragma: no cover
            return False

    def get_mounted_cache_disk_name(self) -> str | None:
        """Resolves the GCE disk name currently mounted at MOUNT_PATH."""
        res = self._run(
            "resolve mounted cache disk name",
            ["get-mounted-disk", "-mount-point", str(self.MOUNT_PATH)],
            stdout=self.m.raw_io.output_text(add_output_log=True),
            ok_ret="any",
            step_test_data=lambda: cast(
                "raw_io_module.TEST_API", self.m.raw_io.test_api
            ).stream_output_text("cache-disk-test-1\n"),
        )
        if res.retcode != 0 or not res.stdout:
            return None
        return res.stdout.strip() or None

    def unmount_shared_cache_disk(
        self,
        step_name: str,
    ) -> bool:
        """Unmounts /mnt/shared-cache without detaching or deleting the GCE disk."""
        try:
            self.m.step(
                step_name,
                ["sudo", MOUNT_DISK_BIN, "--unmount", "--logtostderr"],
                infra_step=True,
                timeout=DEFAULT_CLEANUP_TIMEOUT_SECS,
            )
            return True
        except recipe_api.StepFailure as f:
            if f.result is not None:
                f.result.presentation.status = self.m.step.WARNING
            return False

    def mount_attached_cache_disk(
        self,
        step_name: str,
        disk_name: str,
    ) -> bool:
        """Mounts an already-attached GCE cache disk onto /mnt/shared-cache."""
        try:
            self.m.step(
                step_name,
                [
                    "sudo",
                    MOUNT_DISK_BIN,
                    "--mount",
                    "--existing",
                    "--disk_name",
                    disk_name,
                    "--logtostderr",
                ],
                infra_step=True,
                timeout=DEFAULT_CLEANUP_TIMEOUT_SECS,
            )
            return True
        except recipe_api.StepFailure as f:
            if f.result is not None:
                f.result.presentation.status = self.m.step.WARNING
            return False

    def _check_commit_distance(
        self,
        cached_revision: str,
        integration_remote: str,
        integration_ref: str,
        max_commit_distance: int,
    ) -> int | None:
        """Returns commit distance from cached_revision to HEAD, or None on error."""
        if cached_revision == integration_ref:
            return 0
        try:
            commits = self.m.gitiles.log(
                integration_remote,
                integration_ref,
                limit=max_commit_distance + 1,
                step_name="check sticky cache commit distance",
                test_data=[{"id": cached_revision}],
            )
        except recipe_api.StepFailure as f:
            if f.result is not None:
                f.result.presentation.status = self.m.step.WARNING
            return None
        for idx, commit in enumerate(commits):
            if commit.get("id") == cached_revision:
                return idx
        return max_commit_distance + 1

    def _is_metadata_fresh(
        self,
        metadata: dict[str, Any],
        now: int,
        idle_ttl_secs: int,
        max_lifetime_secs: int,
        integration_remote: str | None = None,
        integration_ref: str | None = None,
        max_commit_distance: int = DEFAULT_STICKY_MAX_COMMIT_DISTANCE,
    ) -> tuple[bool, str]:
        """Validates status, commit distance, and TTL timestamps in sticky metadata."""
        actual_status = metadata.get("status")
        if actual_status != "SUCCESS":
            return (
                False,
                f"Previous build status was {actual_status} (expected SUCCESS)",
            )

        last_build_ts = metadata.get("timestamp")
        if type(last_build_ts) is not int or last_build_ts <= 0:
            return (
                False,
                f"Invalid or missing timestamp in sticky metadata: {last_build_ts}",
            )

        mounted_at = metadata.get("mounted_at")
        if type(mounted_at) is not int or mounted_at <= 0:
            return (
                False,
                f"Invalid or missing mounted_at in sticky metadata: {mounted_at}",
            )

        cached_rev = metadata.get("integration_revision")
        if (
            isinstance(cached_rev, str)
            and cached_rev
            and integration_remote
            and integration_ref
            and max_commit_distance >= 0
        ):
            lifetime_age = now - mounted_at
            if (
                DEFAULT_STICKY_COMMIT_DISTANCE_MAX_LIFETIME_SECS > 0
                and lifetime_age > DEFAULT_STICKY_COMMIT_DISTANCE_MAX_LIFETIME_SECS
            ):
                return (
                    False,
                    f"Sticky cache max lifetime expired: mounted {lifetime_age}s ago "
                    f"(max {DEFAULT_STICKY_COMMIT_DISTANCE_MAX_LIFETIME_SECS}s)",
                )
            dist = self._check_commit_distance(
                cached_rev,
                integration_remote,
                integration_ref,
                max_commit_distance,
            )
            if dist is not None:
                if dist > max_commit_distance:
                    return (
                        False,
                        f"Sticky cache commit distance exceeded (> {max_commit_distance} commits)",
                    )
                return True, ""

        if idle_ttl_secs > 0:
            idle_age = now - last_build_ts
            if idle_age > idle_ttl_secs:
                return (
                    False,
                    f"Sticky cache idle TTL expired: idle for {idle_age}s "
                    f"(max {idle_ttl_secs}s)",
                )

        if max_lifetime_secs > 0:
            lifetime_age = now - mounted_at
            if lifetime_age > max_lifetime_secs:
                return (
                    False,
                    f"Sticky cache max lifetime expired: mounted {lifetime_age}s ago "
                    f"(max {max_lifetime_secs}s)",
                )

        return True, ""

    def _create_sticky_metadata(
        self,
        builder_name: str,
        cache_key: str,
        status: str,
        timestamp: int,
        mounted_at: int,
        disk_name: str | None = None,
        integration_revision: str | None = None,
    ) -> dict[str, Any]:
        """Constructs sticky cache metadata dictionary."""
        metadata: dict[str, Any] = {
            "builder": builder_name,
            "cache_key": cache_key,
            "build_id": str(self.m.buildbucket.build.id),
            "status": status,
            "timestamp": timestamp,
            "mounted_at": mounted_at,
        }
        if disk_name:
            metadata["disk_name"] = disk_name
        if integration_revision:
            metadata["integration_revision"] = integration_revision
        return metadata

    def _resolve_active_disk_name(self) -> str | None:
        """Returns the active disk name, resolving from mount if not already cached."""
        if not self._active_disk_name:
            self._active_disk_name = self.get_mounted_cache_disk_name()
        return self._active_disk_name

    def _try_remount_attached_sticky_disk(
        self,
        builder_name: str,
        expected_key: str,
        now: int,
        idle_ttl_secs: int,
        max_lifetime_secs: int,
        presentation: Any,
        integration_remote: str | None = None,
        integration_ref: str | None = None,
        max_commit_distance: int = DEFAULT_STICKY_MAX_COMMIT_DISTANCE,
    ) -> bool:
        """Checks if expected_key has a warm unmounted disk attached to the VM and mounts it."""
        if not self.m.path.exists(self.swarming_cache_marker_path):
            return False

        try:
            marker_str = self.m.file.read_text(
                "read swarming cache marker",
                self.swarming_cache_marker_path,
                test_data=(
                    '{"builder": "test", "cache_key": "test", '
                    '"disk_name": "cache-disk-test-1", '
                    '"status": "SUCCESS", "timestamp": 1337000000, '
                    '"mounted_at": 1337000000}'
                ),
            )
            marker = self.m.json.loads(marker_str)
        except Exception:
            return False

        target_disk = marker.get("disk_name")
        marker_key = marker.get("cache_key") or marker.get("builder")
        if (
            not target_disk
            or marker_key != expected_key
            or not self.m.path.exists(self.get_disk_by_id_path(target_disk))
        ):
            return False

        is_fresh, _ = self._is_metadata_fresh(
            marker,
            now,
            idle_ttl_secs,
            max_lifetime_secs,
            integration_remote=integration_remote,
            integration_ref=integration_ref,
            max_commit_distance=max_commit_distance,
        )
        if not is_fresh:
            return False

        if not self.mount_attached_cache_disk(
            "mount attached sticky disk", target_disk
        ):
            presentation.step_text = f"Failed to mount attached disk {target_disk}"
            return False

        resolved_mounted_at = marker["mounted_at"]
        in_progress = self._create_sticky_metadata(
            builder_name=builder_name,
            cache_key=expected_key,
            status="IN_PROGRESS",
            timestamp=now,
            mounted_at=resolved_mounted_at,
            disk_name=target_disk,
        )
        try:
            self.m.file.write_json(
                "mark sticky disk in progress",
                self.sticky_metadata_path,
                in_progress,
            )
        except recipe_api.StepFailure as f:
            self.m.step.active_result.presentation.status = self.m.step.WARNING
            presentation.status = self.m.step.WARNING
            presentation.step_text = (
                f"Sticky disk is not writable, falling back to cold mount: {f}"
            )
            return False

        self._sticky_mounted_at = resolved_mounted_at
        self._active_disk_name = target_disk
        self._cache_type = "remounted_sticky_hit"
        prev_build_id = marker.get("build_id", "unknown")
        presentation.step_text = (
            f"Sticky cache hit! Remounted warm disk {target_disk} for {expected_key} "
            f"from build {prev_build_id}"
        )
        presentation.properties["sticky_cache_hit"] = True
        presentation.properties["prev_build_id"] = prev_build_id
        return True

    def check_sticky_cache(
        self,
        builder_name: str,
        cache_key: str | None = None,
        idle_ttl_secs: int = DEFAULT_STICKY_IDLE_TTL_SECS,
        max_lifetime_secs: int = DEFAULT_STICKY_MAX_LIFETIME_SECS,
        integration_remote: str | None = None,
        integration_ref: str | None = None,
        max_commit_distance: int = DEFAULT_STICKY_MAX_COMMIT_DISTANCE,
    ) -> bool:
        """Checks if an existing shared cache disk can be reused for this build."""
        self._sticky_mounted_at = None
        self._active_disk_name = None
        self._preserved_disk = False
        self._cache_type = None
        expected_key = cache_key or builder_name
        now = int(self.m.time.time())

        with self.m.step.nest("check sticky cache reuse") as presentation:
            if self.is_shared_cache_mounted():
                if not self.m.path.exists(self.sticky_metadata_path):
                    presentation.step_text = "No sticky metadata found on cache disk"
                else:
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
                        self.m.step.active_result.presentation.status = (
                            self.m.step.WARNING
                        )
                        presentation.status = self.m.step.WARNING
                        presentation.step_text = f"Failed to read sticky metadata: {f}"
                        metadata = None
                    except Exception as e:
                        presentation.status = self.m.step.WARNING
                        presentation.step_text = f"Failed to parse sticky metadata: {e}"
                        metadata = None

                    if metadata is not None:
                        actual_key = metadata.get("cache_key") or metadata.get(
                            "builder"
                        )
                        is_fresh, not_fresh_reason = self._is_metadata_fresh(
                            metadata,
                            now,
                            idle_ttl_secs,
                            max_lifetime_secs,
                            integration_remote=integration_remote,
                            integration_ref=integration_ref,
                            max_commit_distance=max_commit_distance,
                        )
                        if actual_key == expected_key:
                            if not is_fresh:
                                presentation.step_text = not_fresh_reason
                                return False

                            resolved_mounted_at = metadata["mounted_at"]
                            disk_name = metadata.get("disk_name")
                            in_progress = self._create_sticky_metadata(
                                builder_name=builder_name,
                                cache_key=expected_key,
                                status="IN_PROGRESS",
                                timestamp=now,
                                mounted_at=resolved_mounted_at,
                                disk_name=disk_name,
                            )
                            try:
                                self.m.file.write_json(
                                    "mark sticky disk in progress",
                                    self.sticky_metadata_path,
                                    in_progress,
                                )
                            except recipe_api.StepFailure as f:
                                self.m.step.active_result.presentation.status = (
                                    self.m.step.WARNING
                                )
                                presentation.status = self.m.step.WARNING
                                presentation.step_text = f"Sticky disk is not writable, falling back to cold mount: {f}"
                                return False

                            self._sticky_mounted_at = resolved_mounted_at
                            self._active_disk_name = disk_name
                            self._cache_type = "consecutive_sticky_hit"
                            prev_build_id = metadata.get("build_id", "unknown")
                            presentation.step_text = f"Sticky cache hit! Reusing warm disk for {expected_key} from build {prev_build_id}"
                            presentation.properties["sticky_cache_hit"] = True
                            presentation.properties["prev_build_id"] = prev_build_id
                            return True

                        if is_fresh and metadata.get("disk_name"):
                            # Unmount without detaching or deleting the disk so it remains attached
                            # to the VM as a warm disk for potential future sticky cache hits.
                            if self.unmount_shared_cache_disk(
                                "unmount previous shared cache disk"
                            ):
                                self._preserved_disk = True
                            else:
                                self.cleanup_shared_cache(
                                    "cleanup leftover shared cache", can_fail=True
                                )
                        else:
                            self.cleanup_shared_cache(
                                "cleanup leftover shared cache", can_fail=True
                            )

            if self._try_remount_attached_sticky_disk(
                builder_name=builder_name,
                expected_key=expected_key,
                now=now,
                idle_ttl_secs=idle_ttl_secs,
                max_lifetime_secs=max_lifetime_secs,
                presentation=presentation,
                integration_remote=integration_remote,
                integration_ref=integration_ref,
                max_commit_distance=max_commit_distance,
            ):
                return True

            if not presentation.step_text:
                presentation.step_text = "Shared cache disk is not mounted"
            return False

    def evict_lru_cache_disks(
        self,
        max_attached_disks: int = DEFAULT_MAX_ATTACHED_CACHE_DISKS,
        idle_ttl_secs: int = 0,
        max_lifetime_secs: int = DEFAULT_STICKY_COMMIT_DISTANCE_MAX_LIFETIME_SECS,
    ) -> None:
        """Evicts expired or least-recently-used attached cache disks before a cold mount."""
        max_retained = max(0, max_attached_disks - 1)
        args = [
            "prune-disk-pool",
            "-max-disks",
            str(max_retained),
            "-idle-ttl",
            f"{idle_ttl_secs}s",
            "-max-lifetime",
            f"{max_lifetime_secs}s",
        ]
        try:
            self._run("manage attached cache disks (LRU)", args)
        except recipe_api.StepFailure as f:
            if f.result is not None:
                f.result.presentation.status = self.m.step.WARNING

    def _get_free_gb(
        self,
        step_name: str,
        path: config_types.Path,
    ) -> float | None:
        """Returns available GiB at `path` via POSIX df, or None on failure."""
        res = self.m.step(
            step_name,
            ["df", "-P", "-k", str(path)],
            ok_ret="any",
            stdout=self.m.raw_io.output_text(add_output_log=True),
            step_test_data=lambda: cast(
                "raw_io_module.TEST_API", self.m.raw_io.test_api
            ).stream_output_text(
                "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                f"/dev/sdb 1887436800 838860800 1048576000 45% {path}\n"
            ),
        )
        try:
            if res.retcode != 0 or not res.stdout:
                raise ValueError("df failed")
            lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
            avail_kb = int(lines[1].split()[3])
        except (ValueError, IndexError):
            res.presentation.status = self.m.step.WARNING
            return None
        free_gb = avail_kb / (1024.0 * 1024.0)
        res.presentation.step_text = f"{free_gb:.1f} GiB free"
        return free_gb

    def _get_shared_cache_free_gb(self) -> float | None:
        """Returns available GiB on MOUNT_PATH via POSIX df, or None on failure."""
        return self._get_free_gb("check shared cache free space", self.MOUNT_PATH)

    def get_local_free_gb(self, path: config_types.Path | None = None) -> float | None:
        """Returns available GiB on the local workdir/boot disk, or None on failure."""
        return self._get_free_gb(
            "check local disk free space",
            path or self.m.path.start_dir,
        )

    def record_sticky_metadata(
        self,
        builder_name: str,
        cache_key: str | None = None,
        status: str = "SUCCESS",
        integration_revision: str | None = None,
        min_free_gb: int = DEFAULT_STICKY_MIN_FREE_GB,
    ) -> None:
        """Records metadata on the shared cache disk marking it clean for reuse."""
        if not self.m.buildbucket_util.is_tryjob:
            return
        now = int(self.m.time.time())
        mounted_at = self._sticky_mounted_at or now
        effective_key = cache_key or builder_name
        with self.m.step.nest("record sticky shared cache metadata") as presentation:
            free_gb = self._get_shared_cache_free_gb()
            if free_gb is not None and free_gb < min_free_gb:
                presentation.status = self.m.step.WARNING
                presentation.step_text = (
                    f"Low free space ({free_gb:.1f} GiB < {min_free_gb} GiB); "
                    "clearing sticky metadata so next build refreshes from CI snapshot"
                )
                self.clear_sticky_metadata()
                return
            disk_name = self._resolve_active_disk_name()
            metadata = self._create_sticky_metadata(
                builder_name=builder_name,
                cache_key=effective_key,
                status=status,
                timestamp=now,
                mounted_at=mounted_at,
                disk_name=disk_name,
                integration_revision=integration_revision,
            )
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
                if disk_name:
                    pool_args = [
                        "record-disk",
                        "-disk-name",
                        disk_name,
                        "-builder-name",
                        builder_name,
                        "-cache-key",
                        effective_key,
                        "-build-id",
                        str(self.m.buildbucket.build.id),
                        "-mounted-at",
                        str(mounted_at),
                    ]
                    self._run("update lru disk registry", pool_args)
            except recipe_api.StepFailure as f:
                self.m.step.active_result.presentation.status = self.m.step.WARNING
                presentation.status = self.m.step.WARNING
                presentation.step_text = f"Failed to record sticky metadata: {f}"

    def clear_sticky_metadata(self) -> None:
        """Removes sticky metadata from disk and Swarming cache so failed builds un-advertise the cache."""
        if not self.m.buildbucket_util.is_tryjob:
            return
        try:
            self.m.file.remove(
                "remove disk sticky metadata",
                self.sticky_metadata_path,
            )
        except recipe_api.StepFailure:
            self.m.step.active_result.presentation.status = self.m.step.WARNING
        try:
            self.m.file.rmcontents(
                "clear swarming shared_cache marker",
                self.swarming_cache_dir,
            )
        except recipe_api.StepFailure:
            self.m.step.active_result.presentation.status = self.m.step.WARNING

    def mount_shared_cache(
        self,
        step_name: str,
        builder_name: str,
        cache_key: str | None = None,
        max_retained_generations: int | None = 1,
        timeout: int | None = None,
        allow_sticky_reuse: bool | None = None,
        integration_remote: str | None = None,
        integration_ref: str | None = None,
        max_commit_distance: int = DEFAULT_STICKY_MAX_COMMIT_DISTANCE,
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
                builder_name,
                cache_key=cache_key,
                integration_remote=integration_remote,
                integration_ref=integration_ref,
                max_commit_distance=max_commit_distance,
            ):
                presentation.step_text = "Reusing warm sticky shared cache disk"
                presentation.properties["cache_status"] = "sticky_hit"
                return True

            self._sticky_mounted_at = int(self.m.time.time())
            self._active_disk_name = None
            self._cache_type = "snapshot_cold_mount"
            presentation.properties["cache_status"] = "cold_mount"

            if not self._preserved_disk:
                self.cleanup_shared_cache(
                    "cleanup leftover shared cache", can_fail=True
                )

            if allow_sticky_reuse:
                self.evict_lru_cache_disks()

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
                if f.result is not None:
                    f.result.presentation.status = self.m.step.WARNING
                # Pass a non-existent cache key ("clean") so mount-cache matches
                # zero existing snapshots and provisions a blank shared cache disk.
                self._cache_type = "clean_mount"
                presentation.properties["cache_status"] = "clean_mount"
                clean_timeout = min(timeout, DEFAULT_CLEAN_MOUNT_TIMEOUT_SECS)
                clean_args = [
                    "mount-cache",
                    "--builder-name",
                    builder_name,
                    "--cache-key",
                    "clean",
                ]
                for attempt in range(len(CLEAN_MOUNT_RETRY_BACKOFF_SECS) + 1):
                    self.cleanup_shared_cache(
                        "cleanup failed shared cache mount"
                        if attempt == 0
                        else f"cleanup failed shared cache mount (retry {attempt})",
                        can_fail=True,
                    )
                    step_label = (
                        "mount clean cache directory"
                        if attempt == 0
                        else f"mount clean cache directory (retry {attempt})"
                    )
                    try:
                        self._run(step_label, clean_args, timeout=clean_timeout)
                        break
                    except recipe_api.StepFailure:
                        if attempt >= len(CLEAN_MOUNT_RETRY_BACKOFF_SECS):
                            raise
                        self.m.time.sleep(CLEAN_MOUNT_RETRY_BACKOFF_SECS[attempt])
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
        disk_name: str | None = None,
        timeout: int | None = None,
        can_fail: bool = False,
    ) -> bool:
        """Cleans up the shared cache GCE persistent disk.

        Returns True if cleanup succeeded, False otherwise (when can_fail=True).
        """
        if timeout is None:
            timeout = DEFAULT_CLEANUP_TIMEOUT_SECS
        args = ["cleanup"]
        if disk_name:
            args.extend(["--disk-name", disk_name])
        try:
            self._run(step_name, args, timeout=timeout)
            return True
        except recipe_api.StepFailure as f:
            if not can_fail:
                raise
            if f.result is not None:
                f.result.presentation.status = self.m.step.WARNING
            return False

    def delete_old_cache_entries(
        self,
        step_name: str,
        projects: Sequence[str] | None = None,
        zones: Sequence[str] | None = None,
        builder_name: str | None = None,
        cache_key: str | None = None,
        max_retained_generations: int | None = 1,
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
                "step_test_data": lambda: cast(
                    "raw_io_module.TEST_API", self.m.raw_io.test_api
                ).stream_output_text("us-central1-b\n", name="stdout"),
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
