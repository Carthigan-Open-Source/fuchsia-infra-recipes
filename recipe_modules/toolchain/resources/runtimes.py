# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""Script to emit runtimes.json for Clang toolchain

This script works by taking a "prototype" spec as input, refining it, and
outputting the final runtimes.json spec. Refinement means adding possible
"debug" and "breakpad" entries for every runtime in the input spec.
"""

# [VPYTHON:BEGIN]
# python_version: "2.7"
# wheel <
#   name: "fuchsia/python/wheels/attrs-py2_py3"
#   version: "version:19.3.0"
# >
# wheel <
#   name: "fuchsia/python/wheels/configparser-py2_py3"
#   version: "version:4.0.2"
# >
# wheel <
#   name: "fuchsia/python/wheels/contextlib2-py2_py3"
#   version: "version:0.6.0"
# >
# wheel <
#   name: "fuchsia/python/wheels/functools32-py2"
#   version: "version:3.2.3.post2"
# >
# wheel <
#   name: "fuchsia/python/wheels/importlib_metadata-py2_py3"
#   version: "version:1.7.0"
# >
# wheel <
#   name: "fuchsia/python/wheels/jsonschema-py2_py3"
#   version: "version:3.2.0"
# >
# wheel <
#   name: "fuchsia/python/wheels/pathlib2-py2_py3"
#   version: "version:2.3.5"
# >
# wheel <
#   name: "fuchsia/python/wheels/pyrsistent/${vpython_platform}"
#   version: "version:0.16.0"
# >
# wheel <
#   name: "fuchsia/python/wheels/scandir/${vpython_platform}"
#   version: "version:1.10.0"
# >
# wheel <
#   name: "fuchsia/python/wheels/six-py2_py3"
#   version: "version:1.15.0"
# >
# wheel <
#   name: "fuchsia/python/wheels/zipp-py2_py3"
#   version: "version:1.2.0"
# >
# [VPYTHON:END]


import argparse
import collections
import json
import jsonschema
import os
import re
import subprocess
import sys

SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "array",
    "items": {
        "type": "object",
        "required": ["target", "runtime"],
        "properties": {
            "target": {"type": "array", "items": {"type": "string"}},
            "runtime": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "dist": {"type": "string"},
                        "soname": {"type": "string"},
                    },
                    "required": ["dist", "soname"],
                },
            },
            "cflags": {"type": "array", "items": {"type": "string"}},
            "ldflags": {"type": "array", "items": {"type": "string"}},
        },
    },
}

DUMP_SYMS_SWITCHES = ["-r", "-n", "<_>", "-o", "Fuchsia"]


def read_build_id(readelf, filename):
    p = subprocess.Popen(
        [readelf, "-n", filename], stdout=subprocess.PIPE, env={"LC_ALL": "C"}
    )
    stdout, _ = p.communicate()
    if p.returncode != 0:
        raise Exception("failed to read notes")
    match = re.search(r"Build ID: ([a-zA-Z0-9_-]+)", stdout)
    if not match:
        raise Exception("build ID missing")
    return match.group(1)


def refine_entry(dirname, build_id_repo, readelf, dump_syms, entry):
    def full_filename(filename):
        return os.path.realpath(os.path.join(dirname, filename))

    build_id = read_build_id(readelf, full_filename(entry["dist"]))
    build_id_path = build_id_repo + "/%s/%s" % (build_id[0:2], build_id[2:])
    debug_file = build_id_path + ".debug"
    entry["debug"] = build_id_path + ".debug"
    if dump_syms is not None:
        breakpad_file = build_id_path + ".sym"
        with open(full_filename(breakpad_file), "w") as f:
            subprocess.check_call(
                [dump_syms] + DUMP_SYMS_SWITCHES + [full_filename(debug_file)], stdout=f
            )
        entry["breakpad"] = breakpad_file
    return entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", default=os.getcwd(), help="runtime.json directory")
    parser.add_argument(
        "--build-id-repo",
        default=".build-id",
        help="build-id repo path, relative to runtime.json directory",
    )
    parser.add_argument("--dump_syms", help="path to Breakpad dump_syms utility")
    parser.add_argument("--readelf", required=True, help="path to readelf utility")
    args = parser.parse_args()

    runtimes = json.load(sys.stdin)
    jsonschema.validate(runtimes, schema=SCHEMA)
    for configuration in runtimes:
        for runtime in configuration["runtime"]:
            runtime = refine_entry(
                args.dir, args.build_id_repo, args.readelf, args.dump_syms, runtime
            )

    json.dump(runtimes, sys.stdout, indent=2, sort_keys=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())
