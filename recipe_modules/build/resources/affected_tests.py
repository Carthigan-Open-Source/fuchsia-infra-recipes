# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

import argparse
import collections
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
    parser.add_argument(
        "--ninja-out", required=False, help="Path to write Ninja output to"
    )
    args = parser.parse_args()

    # Index tests.json
    tests = json.load(args.tests_json)
    stamp_to_test_names = collections.defaultdict(set)
    for entry in tests:
        name = entry["test"]["name"]
        label = entry["test"]["label"]
        # Transform GN label to stamp action name, for example:
        # "//my/gn:path($my_toolchain)" -> "obj/my/gn/path.stamp"
        stamp = os.path.join(
            "obj", label[2:].partition("(")[0].replace(":", "/") + ".stamp"
        )
        stamp_to_test_names[stamp].add(name)

    # Touch all changed files so they're newer than any stamps
    for changed in args.changed_srcs:
        if os.path.exists(changed) and not changed.endswith("BUILD.gn"):
            os.utime(changed, None)

    # Find all stale stamps
    ninja_output = []
    for buildtype in (".zircon", ""):
        ninja_output += (
            subprocess.check_output(
                [
                    args.ninja,
                    "-C",
                    args.out_dir + buildtype,
                    "-d",
                    "explain",
                    "-n",
                    "-v",
                ],
                stderr=subprocess.STDOUT,
            )
            .decode("UTF-8")
            .splitlines()
        )
    stale_stamps = [line.partition("] ")[2] for line in ninja_output]
    if args.ninja_out:
        with open(args.ninja_out, "wt") as outfile:
            outfile.write("\n".join(ninja_output))

    # Check stale stamps against test names
    affected_tests = set()
    for stamp in stale_stamps:
        if "touch " in stamp and "obj/" in stamp:
            test_names = stamp_to_test_names[stamp[stamp.index("obj/") :]]
            affected_tests = affected_tests.union(test_names)

    for test in sorted(affected_tests):
        print(test)


if __name__ == "__main__":
    main()
