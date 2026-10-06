#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys

BYTES_PER_GB = 1024**3
DEFAULT_MIN_FREE_GB = 150


def prune_lru_caches(
    swarming_caches_dir: str, current_cache_key: str, min_free_bytes: int
) -> int:
    """Removes oldest unused cache directories until min_free_bytes is available.

    Returns the number of directories pruned.
    """
    if not os.path.isdir(swarming_caches_dir):
        return 0

    try:
        _, _, free = shutil.disk_usage(swarming_caches_dir)
        if free >= min_free_bytes:
            return 0
    except OSError:
        return 0

    candidates = []
    try:
        for entry in os.scandir(swarming_caches_dir):
            if entry.is_dir() and entry.name != current_cache_key:
                try:
                    stat = entry.stat()
                    candidates.append((stat.st_mtime, entry.path))
                except OSError:
                    pass
    except OSError:
        return 0

    candidates.sort(key=lambda x: x[0])
    pruned = 0
    for _, dir_path in candidates:
        try:
            shutil.rmtree(dir_path)
            pruned += 1
            _, _, free = shutil.disk_usage(swarming_caches_dir)
            if free >= min_free_bytes:
                break
        except Exception as e:
            sys.stderr.write(f"Warning: Failed to prune {dir_path}: {e}\n")
            continue

    return pruned


def cleanup_symlink_on_fallback(swarming_cache_dir: str) -> None:
    """Removes swarming_cache_dir if it is a symlink to prevent fallback builds

    from writing through to an unavailable or full networked disk.
    """
    if os.path.islink(swarming_cache_dir):
        try:
            os.unlink(swarming_cache_dir)
        except OSError as e:
            sys.stderr.write(f"Warning: Failed to unlink {swarming_cache_dir}: {e}\n")


def output_result(result: dict, output_file: str | None = None) -> int:
    payload = json.dumps(result, indent=2)
    print(payload)
    if output_file:
        with open(output_file, "w") as f:
            f.write(payload)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify networked disk and setup symlink indirection for Swarming cache."
    )
    parser.add_argument(
        "--disk-root", required=True, help="Networked disk root mount point."
    )
    parser.add_argument("--cache-key", required=True, help="Cache key identifier.")
    parser.add_argument(
        "--swarming-cache-dir",
        required=True,
        help="Swarming cache path ([CACHE]/incremental).",
    )
    parser.add_argument(
        "--min-free-gb",
        type=int,
        default=DEFAULT_MIN_FREE_GB,
        help="Minimum free GB required.",
    )
    parser.add_argument(
        "--json-output", default=None, help="Optional path to write JSON status output."
    )

    args = parser.parse_args()

    disk_root = os.path.abspath(args.disk_root)
    swarming_cache_dir = os.path.abspath(args.swarming_cache_dir)

    is_test_root = (
        disk_root.startswith("/tmp")
        or disk_root.startswith("/var/tmp")
        or "/test" in disk_root
    )
    if not os.path.isdir(disk_root) and is_test_root:
        try:
            os.makedirs(disk_root, exist_ok=True)
        except OSError as e:
            sys.stderr.write(
                f"Failed to create test disk root {disk_root}: {e}, trying cache parent\n"
            )
            try:
                cache_parent = os.path.dirname(swarming_cache_dir)
                named_builder_cache = os.path.join(cache_parent, "builder")
                if os.path.isdir(named_builder_cache):
                    fallback_test_root = os.path.join(
                        named_builder_cache, "test-networked-disk"
                    )
                else:
                    fallback_test_root = os.path.join(
                        cache_parent, "test-networked-disk"
                    )
                os.makedirs(fallback_test_root, exist_ok=True)
                disk_root = fallback_test_root
            except OSError as e2:
                sys.stderr.write(f"Failed to create fallback test root: {e2}\n")

    min_free_gb = (
        10
        if (is_test_root and args.min_free_gb == DEFAULT_MIN_FREE_GB)
        else args.min_free_gb
    )
    min_free_bytes = min_free_gb * BYTES_PER_GB

    result = {
        "status": "error",
        "cache_status": "miss",
        "fallback": False,
        "fallback_reason": None,
        "target_dir": None,
        "pruned_count": 0,
        "free_gb": 0.0,
    }

    # Check if disk_root exists and is writable
    if not os.path.isdir(disk_root):
        result["fallback"] = True
        result["fallback_reason"] = "networked_disk_missing"
        result["message"] = (
            f"Networked disk root {disk_root} does not exist or is not a directory."
        )
        cleanup_symlink_on_fallback(swarming_cache_dir)
        return output_result(result, args.json_output)

    if not os.access(disk_root, os.W_OK):
        result["fallback"] = True
        result["fallback_reason"] = "networked_disk_read_only"
        result["message"] = f"Networked disk root {disk_root} is not writable."
        cleanup_symlink_on_fallback(swarming_cache_dir)
        return output_result(result, args.json_output)

    # Check space and prune LRU
    swarming_caches_dir = os.path.join(disk_root, "swarming_caches")
    os.makedirs(swarming_caches_dir, exist_ok=True)

    pruned = prune_lru_caches(swarming_caches_dir, args.cache_key, min_free_bytes)
    result["pruned_count"] = pruned

    try:
        _, _, free_bytes = shutil.disk_usage(disk_root)
        result["free_gb"] = round(free_bytes / BYTES_PER_GB, 2)
        if free_bytes < min_free_bytes:
            result["fallback"] = True
            result["fallback_reason"] = "networked_disk_insufficient_space"
            result["message"] = (
                f"Networked disk has insufficient free space "
                f"({result['free_gb']} GB < {args.min_free_gb} GB)."
            )
            cleanup_symlink_on_fallback(swarming_cache_dir)
            return output_result(result, args.json_output)
    except OSError as e:
        result["fallback"] = True
        result["fallback_reason"] = "networked_disk_stat_failed"
        result["message"] = f"Failed to check disk usage on {disk_root}: {e}"
        cleanup_symlink_on_fallback(swarming_cache_dir)
        return output_result(result, args.json_output)

    # Target cache directory
    target_dir = os.path.join(swarming_caches_dir, args.cache_key)
    result["target_dir"] = target_dir

    # Check for corruption guard file
    guard_file = os.path.join(target_dir, ".GUARD_FILE")
    symlink_guard = os.path.join(swarming_cache_dir, ".GUARD_FILE")
    cache_corrupted = os.path.exists(guard_file) or os.path.exists(symlink_guard)

    if cache_corrupted:
        sys.stderr.write(
            f"Detected guard file; wiping corrupted cache at {target_dir}\n"
        )
        shutil.rmtree(target_dir, ignore_errors=True)
        os.makedirs(target_dir, exist_ok=True)
        result["cache_status"] = "clean_rebuild"
    else:
        ninja_file = os.path.join(target_dir, "out", "default", "build.ninja")
        if os.path.isfile(ninja_file):
            result["cache_status"] = "hit"
        else:
            result["cache_status"] = "miss"
        os.makedirs(target_dir, exist_ok=True)
        try:
            os.utime(target_dir, None)
        except OSError:
            pass

    # Ensure swarming_cache_dir is a symlink pointing to target_dir
    os.makedirs(os.path.dirname(swarming_cache_dir), exist_ok=True)

    if os.path.islink(swarming_cache_dir):
        raw_target = os.readlink(swarming_cache_dir)
        if raw_target != target_dir and os.path.realpath(
            swarming_cache_dir
        ) != os.path.realpath(target_dir):
            os.unlink(swarming_cache_dir)
            os.symlink(target_dir, swarming_cache_dir)
    elif os.path.exists(swarming_cache_dir):
        shutil.rmtree(swarming_cache_dir, ignore_errors=True)
        os.symlink(target_dir, swarming_cache_dir)
    else:
        os.symlink(target_dir, swarming_cache_dir)

    result["status"] = "success"
    return output_result(result, args.json_output)


if __name__ == "__main__":
    sys.exit(main())
