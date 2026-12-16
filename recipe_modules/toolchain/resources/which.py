#!/usr/bin/env vpython3

# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import argparse
import shutil
import sys


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("cmd")
    args = parser.parse_args()
    path = shutil.which(args.cmd)
    if path:
        print(path)
    else:
        print(f"{args.cmd} not found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
