#!/usr/bin/env python3
# Copyright 2018 The LUCI Authors. All rights reserved.
# Use of this source code is governed under the Apache License, Version 2.0
# that can be found in the LICENSE file.
#
# TODO(crbug.com/903435): Delete this file once the bug is fixed.

"""Simple script for creating links for an arbitrary number of path pairs."""

from __future__ import annotations

import argparse
import errno
import json
import os
import shutil
import sys
from collections.abc import Sequence


def main(args: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description="Create hardlinks")
    parser.add_argument(
        "--link-json",
        help="Simple JSON mapping of a source to a linkname",
        required=True,
    )
    parsed_args = parser.parse_args(args)
    with open(parsed_args.link_json) as f:
        links = json.load(f)

    made_dirs = set()

    def make_parent_dirs(path: str) -> None:
        path = os.path.dirname(path)
        if path in made_dirs:
            return
        try:
            os.makedirs(path, 0o777)
        except OSError as ex:
            if ex.errno != errno.EEXIST:
                raise
        while path and path not in made_dirs:
            made_dirs.add(path)
            path = os.path.dirname(path)

    for target, linknames in list(links.items()):
        for linkname in linknames:
            make_parent_dirs(linkname)
            # TODO(crbug.com/903435): Use symlinks if support is added.
            # Otherwise, try to get os.link() to work. Currently os.link() gives
            # permission issues, so this script just copies the files instead of
            # hardlinking them.
            if os.path.isdir(target):
                shutil.copytree(target, linkname)
            else:
                shutil.copy(target, linkname)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
