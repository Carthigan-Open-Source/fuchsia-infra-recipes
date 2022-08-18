#!/usr/bin/env python
# Copyright 2018 The LUCI Authors. All rights reserved.
# Use of this source code is governed under the Apache License, Version 2.0
# that can be found in the LICENSE file.
#
# TODO(crbug.com/1216363): Delete this file and the associated .vpython file
# once the bug is fixed.

"""Simple script for creating links for an arbitrary number of path pairs."""

import argparse
import errno
import json
import os
import sys
import shutil


def main(args):
    parser = argparse.ArgumentParser(description="Create hardlinks")
    parser.add_argument(
        "--link-json",
        help="Simple JSON mapping of a source to a linkname",
        required=True,
    )
    args = parser.parse_args()
    with open(args.link_json, "r") as f:
        links = json.load(f)

    made_dirs = set()

    def make_parent_dirs(path):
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

    preserve_symlinks = os.environ.get("PRESERVE_SYMLINKS") == "1"

    for target, linknames in list(links.items()):
        for linkname in linknames:
            make_parent_dirs(linkname)
            # TODO(crbug.com/1216363): Use symlinks if support is added.
            # Otherwise, try to get os.link() to work. Currently os.link() gives
            # permission issues, so this script just copies the files instead of
            # hardlinking them.
            if os.path.isdir(target):
                shutil.copytree(target, linkname, symlinks=preserve_symlinks)
            else:
                shutil.copy(target, linkname)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
