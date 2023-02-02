# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import argparse
import os
import shutil


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-dir")
    parser.add_argument("--dest-dir")
    args = parser.parse_args()

    for directory in os.listdir(args.source_dir):
        directory = os.path.join(args.source_dir, directory)
        for root, _, files in os.walk(directory):
            for f in files:
                source_file = os.path.join(root, f)
                relpath = os.path.relpath(source_file, directory)
                dest_file = os.path.join(args.dest_dir, relpath)
                if os.path.exists(dest_file):
                    continue
                if not os.path.exists(os.path.dirname(dest_file)):
                    os.makedirs(os.path.dirname(dest_file))
                shutil.copy(source_file, dest_file)


if __name__ == "__main__":
    main()
