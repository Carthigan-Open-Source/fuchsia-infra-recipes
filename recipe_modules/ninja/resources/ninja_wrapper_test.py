#!/usr/bin/env python3
# Copyright 2017 The Chromium Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# This ninja_wrapper.py code is copied (drastically simplified) from
# https://cs.chromium.org/chromium/build/scripts/slave/recipe_modules/chromium/resources/ninja_wrapper.py?g=0

import unittest

import ninja_wrapper

_NINJA_STDOUT = """[35792/53672] CXX successful/a.o
[35793/53672] CXX a.o b.o
FAILED: a.o b.o
failed edge output line 1
failed edge output line 2
failed edge output line 3
[35794/53672] CXX successful/b.o
[35795/53672] CXX c.o
FAILED: c.o
failed edge output line 1
failed edge output line 2
ninja: build stopped: subcommand failed."""


class NinjaWrapperTestCase(unittest.TestCase):
    def test_parse_ninja_stdout(self):
        ninja_parser = ninja_wrapper.NinjaBuildOutputStreamingParser()
        for line in _NINJA_STDOUT.splitlines():
            ninja_parser.parse(line)
        expected_list = [
            "[35793/53672] CXX a.o b.o",
            "FAILED: a.o b.o",
            "failed edge output line 1",
            "failed edge output line 2",
            "failed edge output line 3",
            "[35795/53672] CXX c.o",
            "FAILED: c.o",
            "failed edge output line 1",
            "failed edge output line 2",
        ]
        self.assertListEqual(ninja_parser.failure_lines, expected_list)

    def test_parse_args_with_file(self):
        expected_file_name = "file.txt"
        expected_ninja_cmd = [
            "ninja",
            "-w",
            "dupbuild=err",
            "-C",
            "build/path",
            "target1",
            "target2",
        ]
        args = ["--failure_output", expected_file_name]
        args.append("--")
        args.extend(expected_ninja_cmd)
        options = ninja_wrapper.parse_args(args)
        self.assertListEqual(expected_ninja_cmd, options.ninja_cmd)
        self.assertEqual(expected_file_name, options.failure_output)

    def test_parse_args_without_file(self):
        expected_ninja_cmd = [
            "ninja",
            "-w",
            "dupbuild=err",
            "-C",
            "build/path",
            "target1",
            "target2",
        ]
        args = []
        args.append("--")
        args.extend(expected_ninja_cmd)
        options = ninja_wrapper.parse_args(args)
        self.assertListEqual(expected_ninja_cmd, options.ninja_cmd)
        self.assertIsNone(options.failure_output)


if __name__ == "__main__":
    unittest.main()
