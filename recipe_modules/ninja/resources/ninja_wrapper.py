#!/usr/bin/env python
# Copyright 2017 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# This ninja_wrapper.py code is copied (drastically simplified) from
# https://cs.chromium.org/chromium/build/scripts/slave/recipe_modules/chromium/resources/ninja_wrapper.py?g=0

"""Runs a ninja build command and extracts a concise error message upon failure."""

from __future__ import print_function

import argparse
import re
import subprocess
import sys

_RULE_RE = re.compile(r"^\s*\[\d+/\d+\] (\S+)")
_FAILED_RE = re.compile(r"^\s*FAILED: (.*)$")
_FAILED_END_RE = re.compile(r"^\s*ninja: build stopped:.*")


class NinjaBuildOutputStreamingParser(object):
    """Parses ninja's stdout of build command in streaming way."""

    def __init__(self):
        self._last_line = None
        self._failure_begins = False
        self.failure_lines = []

    def parse(self, line):
        # Trailing whitespace isn't significant, as it doesn't affect the way
        # the line shows up in the logs. However, leading whitespace may be
        # significant, especially for compiler error messages.
        line = line.rstrip()
        if self._failure_begins:
            if not _RULE_RE.match(line) and not _FAILED_END_RE.match(line):
                self.failure_lines.append(line)
            else:
                # Output of failed step ends, save its info.
                self._failure_begins = False
        else:
            failed_nodes_match = _FAILED_RE.match(line)
            self._failure_begins = False
            if failed_nodes_match:
                self._failure_begins = True
                self.failure_lines.extend([self._last_line, line])
        self._last_line = line


def parse_args(args):
    """Parse arguments."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "ninja_cmd",
        nargs="+",
        help=(
            "Ninja build command, e.g., "
            "/absolute/path/to/ninja -C build/path "
            "build_target"
        ),
    )
    parser.add_argument(
        "--failure_output", help=("Save output of failed build edges in file.")
    )
    return parser.parse_args(args)


def main():
    options = parse_args(sys.argv[1:])
    ninja_cmd = options.ninja_cmd

    # No need to parse the output to get a human-friendly message, so just call
    # Ninja directly.
    if not options.failure_output:
        popen = subprocess.Popen(ninja_cmd, universal_newlines=True)
        return popen.wait()

    # Ninja outputs info of build process to stdout whenever it fails or
    # succeeds.
    popen = subprocess.Popen(ninja_cmd, stdout=subprocess.PIPE, universal_newlines=True)
    ninja_parser = NinjaBuildOutputStreamingParser()
    for stdout_line in iter(popen.stdout.readline, ""):
        print(stdout_line, end="")
        ninja_parser.parse(stdout_line)

    popen.stdout.close()
    return_code = popen.wait()
    if return_code and options.failure_output:
        if ninja_parser.failure_lines:
            # Add a blank line to ensure we have a trailing newline.
            ninja_parser.failure_lines.append("")
            output = "\n".join(ninja_parser.failure_lines)
        else:
            output = "Unrecognized failures, please check the original stdout instead."
        with open(options.failure_output, "w") as fw:
            fw.write(output)

    return return_code


if __name__ == "__main__":
    sys.exit(main())
