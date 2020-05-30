# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Script to emit runtimes.json for Clang toolchain."""

import argparse
import collections
import json
import os
import re
import subprocess
import sys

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


def generate_entry(dirname, readelf, dump_syms, soname, filename):
    def full_filename(filename):
        return os.path.realpath(os.path.join(dirname, "lib", filename))

    build_id = read_build_id(readelf, full_filename(filename))
    build_id_path = "debug/.build-id/%s/%s" % (build_id[0:2], build_id[2:])
    debug_file = build_id_path + ".debug"
    entry = {"soname": soname, "dist": filename, "debug": debug_file}
    if dump_syms is not None:
        breakpad_file = build_id_path + ".sym"
        with open(full_filename(breakpad_file), "w") as f:
            subprocess.check_call(
                [dump_syms] + DUMP_SYMS_SWITCHES + [full_filename(debug_file)], stdout=f
            )
        entry["breakpad"] = breakpad_file
    return entry


Target = collections.namedtuple("Target", ["triple", "aliases"])


class TargetAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        targets = getattr(namespace, "target")
        targets.append(Target(triple=values, aliases=[]))


class AliasAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        targets = getattr(namespace, "target")
        if not targets:
            raise argparse.ArgumentError(self, "missing --target")
        targets[-1].aliases.append(values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", default=os.getcwd(), help="Clang directory")
    parser.add_argument("--dump_syms", help="path to Breakpad dump_syms utility")
    parser.add_argument("--readelf", required=True, help="path to readelf utility")
    parser.add_argument(
        "--resource-dir", required=True, help="Clang resource directory"
    )
    parser.add_argument(
        "--target",
        metavar="TRIPLE",
        default=[],
        action=TargetAction,
        help="--target=TRIPLE values to support",
    )
    parser.add_argument(
        "--alias",
        metavar="TRIPLE",
        action=AliasAction,
        help="--target=TRIPLE alias, applies to preceding --target",
    )
    args = parser.parse_args()

    runtimes = []
    for target in args.target:
        runtime_dir = "{resource_dir}/lib/{target}".format(
            resource_dir=args.resource_dir, target=target.triple
        )
        cxx_lib_dir = "{target}/c++".format(target=target.triple)
        for mode_ldflags in [[], ["-static-libstdc++"]]:
            for mode_cflags, mode_multilib, mode_runtimes in [
                ([], "", []),
                (["-fsanitize=address"], "asan/", ["libclang_rt.asan.so"]),
                (["-fsanitize=undefined"], "", ["libclang_rt.ubsan_standalone.so"]),
            ]:
                runtime = [
                    generate_entry(
                        args.dir,
                        args.readelf,
                        args.dump_syms,
                        soname,
                        runtime_dir + "/" + soname,
                    )
                    for soname in mode_runtimes
                ]
                if not mode_ldflags:
                    cxx_lib = [
                        generate_entry(
                            args.dir,
                            args.readelf,
                            args.dump_syms,
                            soname,
                            cxx_lib_dir + "/" + mode_multilib + soname,
                        )
                        for soname in [
                            "libc++.so.2",
                            "libc++abi.so.1",
                            "libunwind.so.1",
                        ]
                    ]
                    runtime.extend(cxx_lib)

                runtimes.append(
                    {
                        "target": [target.triple] + target.aliases,
                        "cflags": mode_cflags,
                        "ldflags": mode_ldflags,
                        "runtime": runtime,
                    }
                )

    json.dump(runtimes, sys.stdout, indent=2, sort_keys=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())
