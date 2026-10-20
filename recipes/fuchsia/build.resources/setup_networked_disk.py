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
MIN_FREE_WARM_GB = 200
MIN_FREE_COLD_GB = 500
MIN_FREE_COLD_LARGE_GB = 850


def is_large_tier(compiler_size: str | None) -> bool:
    """Returns True if the compiler/machine tier is 'large' (e.g. c3-88, c3d-60, n2-64).

    Prioritizes the explicit compiler_size dimension from Buildbucket, and falls
    back to CPU count (>= 60 vCPUs) if compiler_size is omitted or unknown.
    """
    if compiler_size:
        size = compiler_size.lower().strip()
        if "large" in size:
            return True
        if "default" in size or "small" in size:
            return False
    # Large compile tier bots have >= 60 vCPUs (c3-88=88, c3d-60=60, n2-64=64).
    # Default compile tier bots have <= 44 vCPUs (c3-44=44, c3d-30=30, n2-32=32).
    cpus = os.cpu_count()
    if cpus is not None and cpus >= 60:
        return True
    return False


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
    """Ensures swarming_cache_dir is not a symlink to prevent fallback builds
    from writing through to an unavailable or full networked disk.
    """
    if os.path.islink(swarming_cache_dir):
        try:
            os.unlink(swarming_cache_dir)
        except OSError as e:
            sys.stderr.write(f"Warning: Failed to unlink {swarming_cache_dir}: {e}\n")
    os.makedirs(swarming_cache_dir, exist_ok=True)


def output_result(result: dict, output_file: str | None = None) -> int:
    payload = json.dumps(result, indent=2)
    print(payload)
    if output_file:
        with open(output_file, "w") as f:
            f.write(payload)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify networked disk and setup cache indirection for Swarming."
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
        "--compiler-size",
        default=None,
        help="Compiler size tier (e.g. 'large', 'default').",
    )
    parser.add_argument(
        "--min-free-warm-gb",
        type=int,
        default=MIN_FREE_WARM_GB,
        help="Minimum free GB required for warm builds (default: 200).",
    )
    parser.add_argument(
        "--min-free-cold-gb",
        type=int,
        default=None,
        help="Explicit minimum free GB for cold builds (overrides tier defaults).",
    )
    parser.add_argument(
        "--min-free-gb",
        type=int,
        default=None,
        help="Legacy minimum free GB required.",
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

    result = {
        "status": "error",
        "cache_status": "miss",
        "fallback": False,
        "fallback_reason": None,
        "target_dir": None,
        "pruned_count": 0,
        "free_gb": 0.0,
        "required_free_gb": 0,
        "is_warm": False,
        "is_large": False,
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

    swarming_caches_dir = os.path.join(disk_root, "swarming_caches")
    os.makedirs(swarming_caches_dir, exist_ok=True)

    # Target cache directory
    target_dir = os.path.join(swarming_caches_dir, args.cache_key)
    result["target_dir"] = target_dir

    # Check for corruption guard file and warm/cold cache status.
    # api.cache.guard writes .GUARD_FILE into the swarming cache directory
    # ([CACHE]/builder). If a previous build crashed, the guard file persists
    # in the named cache across tasks, indicating the target_dir on the
    # networked disk may be corrupted.
    guard_file = os.path.join(target_dir, ".GUARD_FILE")
    swarming_cache_guard = os.path.join(swarming_cache_dir, ".GUARD_FILE")
    cache_corrupted = os.path.exists(guard_file) or os.path.exists(swarming_cache_guard)

    is_warm = False
    if cache_corrupted:
        sys.stderr.write(
            f"Detected guard file; wiping corrupted cache at {target_dir}\n"
        )
        shutil.rmtree(target_dir, ignore_errors=True)
        os.makedirs(target_dir, exist_ok=True)
        result["cache_status"] = "clean_rebuild"
    else:
        ninja_file = os.path.join(target_dir, "out", "not-default", "build.ninja")
        if os.path.isfile(ninja_file):
            result["cache_status"] = "hit"
            is_warm = True
        elif os.path.isdir(target_dir) and os.listdir(target_dir):
            result["cache_status"] = "hit"
            is_warm = True
        else:
            result["cache_status"] = "miss"

    is_large = is_large_tier(args.compiler_size)
    result["is_warm"] = is_warm
    result["is_large"] = is_large

    # Determine required free space
    if is_test_root:
        required_free_gb = 10
    elif args.min_free_gb is not None:
        # Caller explicitly passed legacy --min-free-gb override
        if (
            args.min_free_warm_gb != MIN_FREE_WARM_GB
            or args.min_free_cold_gb is not None
        ):
            sys.stderr.write(
                "Notice: --min-free-gb passed alongside tier-specific flags; "
                "legacy --min-free-gb override takes precedence.\n"
            )
        required_free_gb = args.min_free_gb
    elif is_warm:
        required_free_gb = args.min_free_warm_gb
    elif args.min_free_cold_gb is not None:
        required_free_gb = args.min_free_cold_gb
    elif is_large:
        required_free_gb = MIN_FREE_COLD_LARGE_GB
    else:
        required_free_gb = MIN_FREE_COLD_GB

    result["required_free_gb"] = required_free_gb
    min_free_bytes = required_free_gb * BYTES_PER_GB

    # Prune LRU caches to reach min_free_bytes
    pruned = prune_lru_caches(swarming_caches_dir, args.cache_key, min_free_bytes)
    result["pruned_count"] = pruned

    try:
        _, _, free_bytes = shutil.disk_usage(disk_root)
        result["free_gb"] = round(free_bytes / BYTES_PER_GB, 2)
        if free_bytes < min_free_bytes:
            result["fallback"] = True
            result["fallback_reason"] = "networked_disk_insufficient_space"
            state_desc = "warm" if is_warm else "cold"
            tier_desc = "large" if is_large else "default"
            result["message"] = (
                f"Networked disk has insufficient free space "
                f"({result['free_gb']} GB < {required_free_gb} GB required for {state_desc} {tier_desc} build)."
            )
            cleanup_symlink_on_fallback(swarming_cache_dir)
            return output_result(result, args.json_output)
    except OSError as e:
        sys.stderr.write(f"Error: Failed to check disk usage on {disk_root}: {e}\n")
        result["fallback"] = True
        result["fallback_reason"] = "networked_disk_stat_failed"
        result["message"] = f"Failed to check disk usage on {disk_root}: {e}"
        cleanup_symlink_on_fallback(swarming_cache_dir)
        return output_result(result, args.json_output)

    # Touch cache directory
    os.makedirs(target_dir, exist_ok=True)
    try:
        os.utime(target_dir, None)
    except OSError:
        pass

    # Ensure swarming_cache_dir is a real directory (NOT a symlink to target_dir).
    # If it is currently a symlink (from earlier tasks), unlink it to prevent
    # Swarming from storing a symlink in /b/s/c, which causes shutil.rmtree to
    # crash with OSError during cache trimming.
    if os.path.islink(swarming_cache_dir):
        try:
            os.unlink(swarming_cache_dir)
        except OSError as e:
            sys.stderr.write(
                f"Warning: Failed to unlink symlink {swarming_cache_dir}: {e}\n"
            )

    os.makedirs(swarming_cache_dir, exist_ok=True)

    # Place a small marker file so Swarming knows this cache exists, without
    # storing hundreds of GBs on /b or confusing Swarming's rmtree cleanup.
    marker_file = os.path.join(swarming_cache_dir, ".cache_marker")
    try:
        with open(marker_file, "w") as f:
            f.write(f"{args.cache_key}\n")
    except OSError as e:
        sys.stderr.write(f"Warning: Failed to write cache marker {marker_file}: {e}\n")

    # Clean up guard file from swarming_cache_dir if present
    if os.path.exists(swarming_cache_guard):
        try:
            os.remove(swarming_cache_guard)
        except OSError as e:
            sys.stderr.write(
                f"Warning: Failed to remove guard file {swarming_cache_guard}: {e}\n"
            )

    result["status"] = "success"
    return output_result(result, args.json_output)


if __name__ == "__main__":
    sys.exit(main())
