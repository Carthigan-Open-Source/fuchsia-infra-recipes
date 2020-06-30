# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import argparse
import json
import os
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(
        description="Finds and runs tests affected by current change"
    )
    parser.add_argument(
        "--tests-json",
        required=True,
        type=argparse.FileType("rb"),
        help="Path to tests.json",
    )
    parser.add_argument(
        "--changed-srcs", required=True, nargs="+", help="Changed source paths"
    )
    parser.add_argument("--ninja", required=True, help="Path to the Ninja executable")
    parser.add_argument(
        "--out-dir", required=True, help="Path to the Fuchsia build directory"
    )
    args = parser.parse_args()

    # Index tests.json
    tests = json.load(args.tests_json)
    stamp_to_test_name = {}
    for entry in tests:
        name = entry["test"]["name"]
        label = entry["test"]["label"]
        # Transform GN label to stamp action name, for example:
        # "//my/gn:path($my_toolchain)" -> "obj/my/gn/path.stamp"
        stamp = os.path.join(
            "obj", label[2:].partition("(")[0].replace(":", "/") + ".stamp"
        )
        stamp_to_test_name[stamp] = name

    # Touch all changed files so they're newer than any stamps
    for changed in args.changed_srcs:
        if os.path.exists(changed):
            os.utime(changed, None)

    # Find all stale stamps
    ninja_output = []
    for buildtype in ("", ".zircon"):
        ninja_output += (
            subprocess.check_output(
                [args.ninja, "-C", args.out_dir + buildtype, "-n", "-v"]
            )
            .decode("UTF-8")
            .splitlines()
        )
    stale_stamps = [line.partition("] ")[2] for line in ninja_output]

    # Check stale stamps against test labels
    affected_labels = {
        stamp_to_test_name.get(stamp[stamp.index("obj/") :])
        for stamp in stale_stamps
        if "touch " in stamp and "obj/" in stamp
    }
    affected_labels.discard(None)

    for label in sorted(affected_labels):
        print(label)


if __name__ == "__main__":
    main()
