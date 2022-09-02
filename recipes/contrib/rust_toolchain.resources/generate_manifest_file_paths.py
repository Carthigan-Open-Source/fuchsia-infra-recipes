#!/usr/bin/env python
# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from os import path
import argparse
import sys


def get_relative_file_paths(manifest_path, pkg_dir):
    file_path_prefix = "file:" + pkg_dir + "/"
    file_path_prefix_len = len(file_path_prefix)
    file_set = set()
    absolute_file_paths = []

    # Disabling pylint here. Python2 does not have encoding param.
    # pylint: disable=unspecified-encoding
    with open(manifest_path, "r") as fp:
        absolute_file_paths = fp.readlines()

    for absolute_file_path in absolute_file_paths:
        assert absolute_file_path.startswith(
            file_path_prefix
        ), "unexpected manifest entry: {}".format(absolute_file_path)

        # Trimming file prefix absolute path
        relative_file_path = absolute_file_path.strip()[file_path_prefix_len:]
        file_set.add(relative_file_path)

    return file_set


def generate_manifest_file_paths(args):
    pkg_dir = args.pkg_dir
    manifests = args.manifests.split(",")
    total_file_set = set()

    for manifest in manifests:
        manifest_path = path.join(pkg_dir, "lib", "rustlib", manifest)
        manifest_file_set = get_relative_file_paths(manifest_path, pkg_dir)

        total_file_set = total_file_set.union(manifest_file_set)

    for file_path in total_file_set:
        print(file_path)


def main():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()

    parser_manifests = subparsers.add_parser("read_manifests")

    parser_manifests.add_argument(
        "--manifests", help="manifests to source files from", required=True
    )
    parser_manifests.add_argument(
        "--pkg-dir", help="absolute package directory", required=True
    )

    parser_manifests.set_defaults(func=generate_manifest_file_paths)

    args = parser.parse_args()
    args.func(args)

    return 0


if __name__ == "__main__":
    sys.exit(main())
