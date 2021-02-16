# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/go",
    "fuchsia/status_check",
    "recipe_engine/platform",
    "recipe_engine/raw_io",
]


def RunSteps(api):
    assert api.go.go_root

    # Build a go package.
    api.go("build", "fuchsia.googlesource.com/foo")

    # Test a go package.
    api.go("test", "fuchsia.googlesource.com/foo")

    # Run a go program.
    input_program = api.raw_io.input(
        """package main

import "fmt"

func main() {
	fmt.Printf("Hello, world.\n")
}""",
        ".go",
    )

    api.go("run", input_program)

    # Run an inline go program.
    api.go.inline(
        """package main

import "fmt"

func main() {
	fmt.Printf("Hello, world.\n")
}"""
    )


def GenTests(api):
    yield (api.status_check.test("basic") + api.platform("linux", 64))
    yield (
        api.status_check.test("fail", status="failure") + api.platform("linux", 64)
    ) + api.step_data(
        "go build", api.raw_io.stream_output("imported and not used\n"), retcode=2
    )
