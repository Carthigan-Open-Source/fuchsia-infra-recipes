# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/gce_disk_manager",
    "recipe_engine/path",
    "recipe_engine/raw_io",
]


def RunSteps(api):
    # Exercises main entry points
    api.gce_disk_manager.mount_shared_cache(
        "test mount shared cache",
        "fake.x64-asan-subbuild",
    )
    api.gce_disk_manager.save_cache_entry(
        "test save cache entry",
        "fake.x64-asan-subbuild",
    )
    api.gce_disk_manager.create_cache_entry(
        "test create cache entry",
        "fake.x64-asan-subbuild",
    )
    api.gce_disk_manager.create_cache_entry(
        "test create cache entry with count",
        "fake.x64-asan-subbuild",
        snapshots_per_disk=3,
    )
    api.gce_disk_manager.cleanup_shared_cache("test cleanup shared cache")
    api.gce_disk_manager.delete_old_cache_entries(
        "test delete old cache entries",
        projects=["project-a", "project-b"],
        zones=["zone-a", "zone-b"],
    )
    api.gce_disk_manager.delete_old_cache_entries(
        "test delete old cache entries default",
    )
    api.gce_disk_manager.delete_old_cache_entries(
        "test delete old cache entries for builder",
        builder_name="fake-builder",
    )
    api.gce_disk_manager.get_latest_snapshot_zone(
        "test get latest snapshot zone",
        "fake-builder",
    )
    api.gce_disk_manager.get_valid_snapshot_zones(
        "test get valid snapshot zones",
        "fake-builder",
    )


def GenTests(api):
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
            "test get latest snapshot zone",
            stdout=api.raw_io.output_text(""),
        )
        + api.step_data(
            "test get valid snapshot zones",
            stdout=api.raw_io.output_text(""),
        )
    )
