#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

BYTES_PER_GB = 1024**3
MIN_TIMEOUT_SECS = 30


def get_directory_size_bytes(path: str, timeout: int = MIN_TIMEOUT_SECS) -> int | None:
    """Best-effort directory size calculation using du.

    Returns total bytes, or None if du fails, times out, or produces invalid output.
    """
    try:
        res = subprocess.run(
            ["du", "-sk", "-H", path],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if res.stderr:
            lines = res.stderr.strip().splitlines()
            if len(lines) > 25:
                sys.stderr.write(
                    "\n".join(lines[:25])
                    + f"\n... ({len(lines) - 25} stderr lines omitted)\n"
                )
            else:
                sys.stderr.write(res.stderr)
        lines = res.stdout.strip().splitlines()
        if lines:
            tokens = lines[-1].split()
            if tokens and tokens[0].isdigit():
                return int(tokens[0]) * 1024
        return None
    except subprocess.TimeoutExpired:
        sys.stderr.write(
            f"Timed out after {timeout}s calculating directory size for {path}\n"
        )
        return None
    except Exception as e:
        sys.stderr.write(f"Failed to calculate directory size for {path}: {e}\n")
        return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Query filesystem and directory disk usage."
    )
    parser.add_argument("--path", required=True, help="Directory to inspect.")
    parser.add_argument(
        "--architecture",
        default="unknown",
        help="Cache architecture identifier (e.g. shared_cache, swarming_cache, clean_build).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=MIN_TIMEOUT_SECS,
        help="Timeout in seconds for du calculation.",
    )
    args = parser.parse_args()

    if not args.path or not args.path.strip():
        sys.stderr.write("Target path cannot be empty\n")
        return 1

    target_path = os.path.abspath(args.path)
    if not os.path.exists(target_path):
        # Target directory may not have been created if build failed before checkout.
        result = {
            "path": target_path,
            "cache_architecture": args.architecture,
            "exists": False,
            "build_size_bytes": None,
            "build_size_gb": None,
            "filesystem": None,
        }
        print(json.dumps(result, indent=2))
        return 0

    try:
        total, used, free = shutil.disk_usage(target_path)
    except OSError as e:
        sys.stderr.write(f"Failed to query disk usage for {target_path}: {e}\n")
        return 1

    util_pct = round((used / total * 100.0), 2) if total > 0 else 0.0

    timeout = max(MIN_TIMEOUT_SECS, args.timeout)

    dir_bytes = get_directory_size_bytes(target_path, timeout=timeout)
    dir_gb = round(dir_bytes / BYTES_PER_GB, 2) if dir_bytes is not None else None

    result = {
        "path": target_path,
        "cache_architecture": args.architecture,
        "exists": True,
        "build_size_bytes": dir_bytes,
        "build_size_gb": dir_gb,
        "filesystem": {
            "total_bytes": total,
            "used_bytes": used,
            "free_bytes": free,
            "total_gb": round(total / BYTES_PER_GB, 2),
            "used_gb": round(used / BYTES_PER_GB, 2),
            "free_gb": round(free / BYTES_PER_GB, 2),
            "utilization_percent": util_pct,
        },
    }

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
