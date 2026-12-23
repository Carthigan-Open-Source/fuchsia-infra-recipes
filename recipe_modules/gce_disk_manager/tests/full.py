# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from recipe_engine import post_process, recipe_api, recipe_test_api

from RECIPE_MODULES.fuchsia import (
    buildbucket_util as buildbucket_util_module,
    gce_disk_manager as gce_disk_manager_module,
    gitiles as gitiles_module,
)
from RECIPE_MODULES.recipe_engine import (
    file as file_module,
    path as path_module,
    raw_io as raw_io_module,
)


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    gce_disk_manager: gce_disk_manager_module.API


@dataclass
class TEST_DEPS(recipe_test_api.RecipeTestApi):
    buildbucket_util: buildbucket_util_module.TEST_API
    file: file_module.TEST_API
    gitiles: gitiles_module.TEST_API
    path: path_module.TEST_API
    raw_io: raw_io_module.TEST_API


def RunSteps(api: DEPS) -> None:
    # Exercises main entry points
    assert len(api.gce_disk_manager.default_snapshot_zones) == 6
    assert api.gce_disk_manager.get_local_free_gb() == 1000.0
    api.gce_disk_manager.mount_shared_cache(
        "test mount shared cache",
        "fake.x64-asan-subbuild",
    )
    _ = api.gce_disk_manager.cache_type
    api.gce_disk_manager.save_cache_entry(
        "test save cache entry",
        "fake.x64-asan-subbuild",
    )
    api.gce_disk_manager.create_cache_entry(
        "test create cache entry",
        "fake.x64-asan-subbuild",
    )
    api.gce_disk_manager.create_cache_entry(
        "test create cache entry with count and source disks",
        "fake.x64-asan-subbuild",
        snapshots_per_disk=1,
        source_disks=1,
    )
    api.gce_disk_manager.save_cache_entry(
        "test save cache entry ci only",
        "fake.x64-asan-subbuild",
        snapshots_per_disk=1,
        source_disks=1,
    )
    api.gce_disk_manager.cleanup_shared_cache("test cleanup shared cache")
    api.gce_disk_manager.cleanup_shared_cache(
        "test cleanup shared cache with disk name", disk_name="test-disk"
    )
    api.gce_disk_manager.delete_old_cache_entries(
        "test delete old cache entries",
        projects=["project-a", "project-b"],
        zones=["zone-a", "zone-b"],
    )
    api.gce_disk_manager.record_sticky_metadata(
        "fake.x64-asan-subbuild",
        cache_key="board=x64/product=core/variants=asan",
        integration_revision="rev_base",
    )
    api.gce_disk_manager.mount_shared_cache(
        "test mount shared cache with key",
        "fake.x64-asan-subbuild",
        cache_key="board=x64/product=core/variants=asan",
        integration_remote="https://fuchsia.googlesource.com/integration",
        integration_ref="refs/heads/main",
    )
    api.gce_disk_manager.clear_sticky_metadata()
    api.gce_disk_manager.save_cache_entry(
        "test save cache entry with key",
        "fake.x64-asan-subbuild",
        cache_key="board=x64/product=core/variants=asan",
    )
    api.gce_disk_manager.delete_old_cache_entries(
        "test delete old cache entries for builder and key",
        builder_name="fake-builder",
        cache_key="board=x64/product=core/variants=asan",
    )
    api.gce_disk_manager.get_valid_snapshot_zones(
        "test get valid snapshot zones with key",
        "fake-builder",
        cache_key="board=x64/product=core/variants=asan",
        zones=(),
    )
    api.gce_disk_manager.delete_old_cache_entries(
        "test delete old cache entries default",
    )
    api.gce_disk_manager.delete_old_cache_entries(
        "test delete old cache entries for builder",
        builder_name="fake-builder",
    )
    api.gce_disk_manager.get_valid_snapshot_zones(
        "test get valid snapshot zones",
        "fake-builder",
    )
    api.gce_disk_manager.sweep_orphaned_cache_disks(
        "test sweep orphaned cache disks",
        projects=["project-a", "project-b"],
        zones=["zone-a", "zone-b"],
        orphan_grace_period="1h",
    )


def GenTests(api: TEST_DEPS) -> Iterator[recipe_test_api.TestData]:
    yield api.test("basic")

    yield (
        api.test("warm_up_ram")
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/cache/.jiri_root"),
            api.path.cast_to_path("/mnt/shared-cache/cache/integration/.git"),
        )
    )

    yield (api.test("tryjob") + api.buildbucket_util.test("tryjob", tryjob=True))

    yield (
        api.test("empty_snapshot_zones")
        + api.step_data(
            "test get valid snapshot zones",
            stdout=api.raw_io.output_text(""),
        )
    )

    yield (
        api.test("get_zones_retry")
        + api.step_data(
            "test get valid snapshot zones",
            retcode=1,
        )
        + api.post_process(
            post_process.StepException,
            "test get valid snapshot zones",
        )
        + api.post_process(
            post_process.StepSuccess,
            "test get valid snapshot zones (2)",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("save_cache_entry_failure")
        + api.step_data(
            "test save cache entry.create cache entry",
            retcode=1,
        )
        + api.post_process(
            post_process.StepException,
            "test save cache entry.create cache entry",
        )
        + api.post_process(
            post_process.MustRun,
            "test create cache entry",
        )
        + api.post_process(
            post_process.StepSuccess,
            "test create cache entry",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("mount_timeout", tryjob=True, status="INFRA_FAILURE")
        + api.step_data(
            "test mount shared cache.mount cache directory",
            times_out_after=601,
        )
        + api.step_data(
            "test mount shared cache.mount clean cache directory",
            retcode=1,
        )
        + api.step_data(
            "test mount shared cache.mount clean cache directory (retry 1)",
            retcode=1,
        )
        + api.step_data(
            "test mount shared cache.mount clean cache directory (retry 2)",
            retcode=1,
        )
        + api.post_process(
            post_process.StepWarning,
            "test mount shared cache.mount cache directory",
        )
        + api.post_process(post_process.StatusException)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("mount_timeout_ci_fallback")
        + api.step_data(
            "test mount shared cache.mount cache directory",
            times_out_after=601,
        )
        + api.step_data(
            "test mount shared cache.cleanup failed shared cache mount",
            retcode=1,
        )
        + api.post_process(
            post_process.StepWarning,
            "test mount shared cache.mount cache directory",
        )
        + api.post_process(
            post_process.StepWarning,
            "test mount shared cache.cleanup failed shared cache mount",
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache.mount clean cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.test("cleanup_failure")
        + api.step_data(
            "test mount shared cache.cleanup leftover shared cache",
            retcode=1,
        )
        + api.post_process(
            post_process.StepWarning,
            "test mount shared cache.cleanup leftover shared cache",
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache.create shared cache directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_hit", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "build_id": "12345", "status": "SUCCESS", "timestamp": 1337000000, "mounted_at": 1337000000}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.check sticky cache reuse",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_idle_ttl_expired", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "build_id": "12345", "status": "SUCCESS", "timestamp": 1336900000, "mounted_at": 1336900000}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_max_lifetime_expired", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "build_id": "12345", "status": "SUCCESS", "timestamp": 1337000000, "mounted_at": 1336000000}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_key_mismatch", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "different-key", "status": "SUCCESS"}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_status_not_success", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "status": "FAILURE"}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_corrupted_json", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text("not-a-valid-json"),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_not_mounted", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=1,
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_mounted_no_metadata", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_read_failure", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.errno("EACCES"),
        )
        + api.post_process(
            post_process.StepWarning,
            "test mount shared cache with key.check sticky cache reuse",
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_write_in_progress_failure", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "build_id": "12345", "status": "SUCCESS", "timestamp": 1337000000, "mounted_at": 1337000000}'
            ),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.mark sticky disk in progress",
            api.file.errno("EROFS"),
        )
        + api.post_process(
            post_process.StepWarning,
            "test mount shared cache with key.check sticky cache reuse",
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_missing_timestamps", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "status": "SUCCESS"}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "record_and_clear_sticky_metadata_failure", tryjob=True
        )
        + api.step_data(
            "record sticky shared cache metadata.write disk metadata",
            api.file.errno("EROFS"),
        )
        + api.step_data(
            "remove disk sticky metadata",
            api.file.errno("EROFS"),
        )
        + api.step_data(
            "clear swarming shared_cache marker",
            api.file.errno("EACCES"),
        )
        + api.post_process(
            post_process.StepWarning,
            "record sticky shared cache metadata",
        )
        + api.post_process(
            post_process.StepWarning,
            "remove disk sticky metadata",
        )
        + api.post_process(
            post_process.StepWarning,
            "clear swarming shared_cache marker",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("record_sticky_metadata_low_free_space", tryjob=True)
        + api.step_data(
            "record sticky shared cache metadata.check shared cache free space",
            stdout=api.raw_io.output_text(
                "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                "/dev/sdb 1887436800 1782579200 104857600 95% /mnt/shared-cache\n"
            ),
        )
        + api.post_process(
            post_process.StepWarning,
            "record sticky shared cache metadata",
        )
        + api.post_process(
            post_process.MustRun,
            "record sticky shared cache metadata.remove disk sticky metadata",
        )
        + api.post_process(
            post_process.MustRun,
            "record sticky shared cache metadata.clear swarming shared_cache marker",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "record sticky shared cache metadata.write disk metadata",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("record_sticky_metadata_df_failure", tryjob=True)
        + api.step_data(
            "record sticky shared cache metadata.check shared cache free space",
            retcode=1,
        )
        + api.post_process(
            post_process.StepWarning,
            "record sticky shared cache metadata.check shared cache free space",
        )
        + api.post_process(
            post_process.MustRun,
            "record sticky shared cache metadata.write disk metadata",
        )
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_hit_attached_disk", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=1,
        )
        + api.path.exists(
            api.path.cache_dir / "shared_cache" / ".sticky_metadata.json",
            api.path.cast_to_path("/dev/disk/by-id/google-cache-disk-asan"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read swarming cache marker",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "disk_name": "cache-disk-asan", "build_id": "222", "status": "SUCCESS", "timestamp": 1337000000, "mounted_at": 1337000000}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.check sticky cache reuse.mount attached sticky disk",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "sticky_cache_key_mismatch_preserves_disk", tryjob=True
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "other-builder", "cache_key": "other-key", "disk_name": "cache-disk-other", "status": "SUCCESS", "timestamp": 1337000000, "mounted_at": 1337000000}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.check sticky cache reuse.unmount previous shared cache disk",
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.manage attached cache disks (LRU)",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "test mount shared cache with key.cleanup leftover shared cache",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "sticky_cache_key_mismatch_remounts_other_disk", tryjob=True
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
            api.path.cache_dir / "shared_cache" / ".sticky_metadata.json",
            api.path.cast_to_path("/dev/disk/by-id/google-cache-disk-asan"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "other-builder", "cache_key": "other-key", "disk_name": "cache-disk-other", "status": "SUCCESS", "timestamp": 1337000000, "mounted_at": 1337000000}'
            ),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read swarming cache marker",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "disk_name": "cache-disk-asan", "build_id": "222", "status": "SUCCESS", "timestamp": 1337000000, "mounted_at": 1337000000}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.check sticky cache reuse.unmount previous shared cache disk",
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.check sticky cache reuse.mount attached sticky disk",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_attached_mount_failure", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=1,
        )
        + api.path.exists(
            api.path.cache_dir / "shared_cache" / ".sticky_metadata.json",
            api.path.cast_to_path("/dev/disk/by-id/google-cache-disk-asan"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read swarming cache marker",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "disk_name": "cache-disk-asan", "build_id": "222", "status": "SUCCESS", "timestamp": 1337000000, "mounted_at": 1337000000}'
            ),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.mount attached sticky disk",
            retcode=1,
        )
        + api.post_process(
            post_process.StepWarning,
            "test mount shared cache with key.check sticky cache reuse.mount attached sticky disk",
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "sticky_cache_attached_marker_unwritable", tryjob=True
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=1,
        )
        + api.path.exists(
            api.path.cache_dir / "shared_cache" / ".sticky_metadata.json",
            api.path.cast_to_path("/dev/disk/by-id/google-cache-disk-asan"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read swarming cache marker",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "disk_name": "cache-disk-asan", "build_id": "222", "status": "SUCCESS", "timestamp": 1337000000, "mounted_at": 1337000000}'
            ),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.mark sticky disk in progress",
            api.file.errno("EROFS"),
        )
        + api.post_process(
            post_process.StepWarning,
            "test mount shared cache with key.check sticky cache reuse.mark sticky disk in progress",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_missing_timestamp", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "status": "SUCCESS"}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_missing_mounted_at", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", "cache_key": "board=x64/product=core/variants=asan", "status": "SUCCESS", "timestamp": 1337000000}'
            ),
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_remount_unmount_failure", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-other", "cache_key": "other-key", "disk_name": "other-disk", "status": "SUCCESS", "timestamp": 1337000000, "mounted_at": 1337000000}'
            ),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.unmount previous shared cache disk",
            retcode=1,
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.cleanup leftover shared cache",
            retcode=1,
        )
        + api.post_process(
            post_process.StepWarning,
            "test mount shared cache with key.check sticky cache reuse.unmount previous shared cache disk",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "resolve_mounted_cache_disk_name_failure", tryjob=True
        )
        + api.step_data(
            "record sticky shared cache metadata.resolve mounted cache disk name",
            retcode=1,
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_swarming_marker_corrupted", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=1,
        )
        + api.path.exists(
            api.path.cache_dir / "shared_cache" / ".sticky_metadata.json",
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read swarming cache marker",
            api.file.read_text("not-a-valid-json"),
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("evict_lru_cache_disks_failure", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.manage attached cache disks (LRU)",
            retcode=1,
        )
        + api.post_process(
            post_process.StepWarning,
            "test mount shared cache with key.manage attached cache disks (LRU)",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "cleanup_shared_cache_failure", status="INFRA_FAILURE"
        )
        + api.step_data("test cleanup shared cache", retcode=1)
        + api.post_process(post_process.StatusException)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_commit_distance_hit", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                f'{{"builder": "fake.x64-asan-subbuild", '
                f'"cache_key": "board=x64/product=core/variants=asan", '
                f'"status": "SUCCESS", "timestamp": 1336900000, '
                f'"mounted_at": 1336900000, '
                f'"integration_revision": "{api.gitiles.hash("fake A hash 2")}"}}'
            ),
        )
        + api.gitiles.log(
            "test mount shared cache with key.check sticky cache reuse.check sticky cache commit distance",
            "A",
            n=3,
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.check sticky cache reuse.check sticky cache commit distance",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_commit_distance_stale", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", '
                '"cache_key": "board=x64/product=core/variants=asan", '
                '"status": "SUCCESS", "timestamp": 1337000000, '
                '"mounted_at": 1337000000, '
                '"integration_revision": "rev_old"}'
            ),
        )
        + api.gitiles.log(
            "test mount shared cache with key.check sticky cache reuse.check sticky cache commit distance",
            "A",
            n=51,
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "sticky_cache_commit_distance_max_lifetime_expired", tryjob=True
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                f'{{"builder": "fake.x64-asan-subbuild", '
                f'"cache_key": "board=x64/product=core/variants=asan", '
                f'"status": "SUCCESS", "timestamp": 1337000000, '
                f'"mounted_at": 1336000000, '
                f'"integration_revision": "{api.gitiles.hash("fake A hash 0")}"}}'
            ),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "test mount shared cache with key.check sticky cache reuse.check sticky cache commit distance",
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "sticky_cache_commit_distance_gitiles_failure_fallback", tryjob=True
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", '
                '"cache_key": "board=x64/product=core/variants=asan", '
                '"status": "SUCCESS", "timestamp": 1337000000, '
                '"mounted_at": 1337000000, '
                '"integration_revision": "rev_cached"}'
            ),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check sticky cache commit distance",
            retcode=1,
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.check sticky cache reuse.check sticky cache commit distance",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test(
            "sticky_cache_commit_distance_exact_match", tryjob=True
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=0,
        )
        + api.path.exists(
            api.path.cast_to_path("/mnt/shared-cache/.sticky_metadata.json"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read sticky metadata",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", '
                '"cache_key": "board=x64/product=core/variants=asan", '
                '"status": "SUCCESS", "timestamp": 1336900000, '
                '"mounted_at": 1336900000, '
                '"integration_revision": "refs/heads/main"}'
            ),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "test mount shared cache with key.check sticky cache reuse.check sticky cache commit distance",
        )
        + api.post_process(
            post_process.DoesNotRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )

    yield (
        api.buildbucket_util.test("sticky_cache_attached_disk_stale", tryjob=True)
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.check if shared cache is mounted",
            retcode=1,
        )
        + api.path.exists(
            api.path.cache_dir / "shared_cache" / ".sticky_metadata.json",
            api.path.cast_to_path("/dev/disk/by-id/google-cache-disk-asan"),
        )
        + api.step_data(
            "test mount shared cache with key.check sticky cache reuse.read swarming cache marker",
            api.file.read_text(
                '{"builder": "fake.x64-asan-subbuild", '
                '"cache_key": "board=x64/product=core/variants=asan", '
                '"disk_name": "cache-disk-asan", "build_id": "222", '
                '"status": "FAILURE", "timestamp": 1337000000, '
                '"mounted_at": 1337000000}'
            ),
        )
        + api.post_process(
            post_process.DoesNotRun,
            "test mount shared cache with key.check sticky cache reuse.mount attached sticky disk",
        )
        + api.post_process(
            post_process.MustRun,
            "test mount shared cache with key.mount cache directory",
        )
        + api.post_process(post_process.StatusSuccess)
        + api.post_process(post_process.DropExpectation)
    )
