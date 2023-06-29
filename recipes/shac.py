# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

"""
Runs static analysis checks defined in shac.star in an arbitrary repository.
"""

from PB.recipes.fuchsia.shac import InputProperties

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/ensure_tool",
    "fuchsia/git_checkout",
    "recipe_engine/properties",
    "recipe_engine/resultdb",
    "recipe_engine/step",
]

PROPERTIES = InputProperties


def RunSteps(api, props):
    checkout_dir, _ = api.git_checkout(repo=props.remote)

    shac_path = api.ensure_tool("shac", api.resource("tool_manifest.json"))
    cmd = [
        shac_path,
        "check",
        # Run checks on all files, not just affected files. New static analysis
        # errors can appear in unaffected files on changes that affect shac
        # Starlark files or any scripts/tools that shac interfaces with, so it
        # can't be assumed that new findings can only show up in affected files.
        "--all",
        "--root",
        checkout_dir,
    ]
    api.step("shac check", api.resultdb.wrap(cmd))


def GenTests(api):
    yield (
        api.buildbucket_util.test("basic")
        + api.properties(remote="https://foo.googlesource.com/bar")
    )
