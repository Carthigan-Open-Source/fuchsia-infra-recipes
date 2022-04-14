#!/usr/bin/env python3
# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
"""Find disabled tests.

This script assumes that it's run in the root directory of a Fuchsia
checkout.
"""
# pylint: disable=consider-using-with,unspecified-encoding

import functools
import json
import os
import sys
import tempfile
import unittest

rust_ext = ".rs"
disabled_rust = "#[ignore"


def main():
    args = sys.argv[1:]
    if len(args) != 2:
        print("Usage: %s <input path> <output path>" % sys.argv[0])
        sys.exit(1)

    input_path, output_path = args[0], args[1]

    disabled_tests = []
    for file in os.listdir(input_path):
        filename = os.fsdecode(file)
        if filename.endswith(rust_ext):
            find_disabled_tests(
                file,
                disabled_tests,
                rust_ext,
                disabled_rust,
            )

    with open(output_path, "w") as f:
        json.dump(disabled_tests, f, indent=1, separators=(",", ": "))


@functools.lru_cache(maxsize=None)
def find_disabled_tests(file_path, disabled_tests, file_ext, disabled_flag):
    line = 1
    with open(file_path) as f:
        for line in f.readlines():
            line = line.strip()
            if line.startswith(disabled_flag):
                disabled_tests.append(
                    {
                        "path": file_path,
                        "line_number": line,
                        "file_type": file_ext,
                    }
                )
            line += 1


class TestFindDisabledTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory("find_disabled_tests")

    def test_basic_file(self):
        got = []
        path = os.path.join(self.tempdir.name, "test.rs")
        with open(path, "w") as f:
            f.write(
                "\n".join(
                    [
                        "#[ignore] // TODO(fxbug.dev/NNNNN) re-enable this test when de-flaked",
                        "fn flaky_test_we_need_to_fix() { ... }",
                    ]
                )
            )
        find_disabled_tests(path, got, rust_ext, disabled_rust)
        want = [
            {"path": path, "line_number": 1, "file_type": ".rs"},
        ]
        self.assertEqual(got, want)

    def tearDown(self):
        self.tempdir.cleanup()


if __name__ == "__main__":
    main()
