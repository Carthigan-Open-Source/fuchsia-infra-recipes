# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import argparse
import os
import shutil
import json


def merge_new_manifest(manifest_json, new_manifest):
    if manifest_json is None:
        manifest_json = new_manifest
    else:
        manifest_json["arch"]["target"].extend(new_manifest["arch"]["target"])

    return manifest_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source_dir")
    args = parser.parse_args()
    dest_dir = os.path.join(args.source_dir, "fuchsia_sdk")
    manifest_json = None

    for directory in os.listdir(args.source_dir):
        directory = os.path.join(args.source_dir, directory)
        for root, _, files in os.walk(directory):
            for f in files:
                source_file = os.path.join(root, f)
                relpath = os.path.relpath(source_file, directory)
                if relpath == "meta/manifest.json":
                    with open(source_file, "r") as manifest_file:
                        new_manifest = json.load(manifest_file)
                    manifest_json = merge_new_manifest(manifest_json, new_manifest)
                    continue
                dest_file = os.path.join(dest_dir, relpath)
                if os.path.exists(dest_file):
                    continue
                if not os.path.exists(os.path.dirname(dest_file)):
                    os.makedirs(os.path.dirname(dest_file))
                shutil.copy(source_file, dest_file)
        shutil.rmtree(directory)

    # Write meta/manifest.json
    dest_file = os.path.join(dest_dir, "meta/manifest.json")
    if not os.path.exists(os.path.dirname(dest_file)):
        os.makedirs(os.path.dirname(dest_file))
    with open(dest_file, "w") as f:
        json.dump(manifest_json, f, indent=2)


if __name__ == "__main__":
    main()
