#!/usr/bin/env python3
# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from types import FrameType
from typing import NoReturn


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch symbolize log files.")
    parser.add_argument("--input", required=True, help="Path to JSON input file.")
    args = parser.parse_args()

    with open(args.input, encoding="utf-8") as f:
        data = json.load(f)

    def sigterm_handler(_sig: int, _frame: FrameType | None) -> NoReturn:
        # Raise SystemExit to trigger finally blocks for cleanup.
        raise SystemExit("Interrupted by SIGTERM")

    signal.signal(signal.SIGTERM, sigterm_handler)

    cmd = data["cmd"]
    file_paths = data["paths"]
    exit_code = 0
    current_tmp_path = None

    try:
        for path in file_paths:
            if not os.path.isfile(path):
                continue
            print(f"Running: {' '.join(cmd)} < {path}", flush=True)
            tmp_path = f"{path}.symbolized"
            current_tmp_path = tmp_path
            try:
                with open(path, "rb") as f_in, open(tmp_path, "wb") as f_out:
                    res = subprocess.run(cmd, stdin=f_in, stdout=f_out)
                if res.returncode != 0:
                    print(
                        f"Error symbolizing {path}: command exited with code "
                        f"{res.returncode}",
                        file=sys.stderr,
                    )
                    exit_code = 1
                    if os.path.isfile(tmp_path):
                        os.remove(tmp_path)
                elif os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 0:
                    # Atomically overwrite the original file with symbolized logs.
                    os.replace(tmp_path, path)
                else:
                    if os.path.isfile(tmp_path):
                        os.remove(tmp_path)
            except OSError as e:
                print(f"OS error processing {path}: {e}", file=sys.stderr)
                exit_code = 1
                if os.path.isfile(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
            finally:
                current_tmp_path = None
    finally:
        if current_tmp_path and os.path.isfile(current_tmp_path):
            try:
                os.remove(current_tmp_path)
            except OSError:
                pass
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
