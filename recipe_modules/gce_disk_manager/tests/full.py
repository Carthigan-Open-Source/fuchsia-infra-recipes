# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/gce_disk_manager",
]


def RunSteps(api):
    # Exercises main entry points
    api.gce_disk_manager.mount_shared_cache(
        "test mount shared cache",
        "fake.x64-asan-subbuild",
    )
    api.gce_disk_manager.create_cache_entry(
        "test create cache entry",
        "fake.x64-asan-subbuild",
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


def GenTests(api):
    yield api.test("basic")
