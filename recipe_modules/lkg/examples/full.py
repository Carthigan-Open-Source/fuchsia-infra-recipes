# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from recipe_engine.recipe_api import Property

DEPS = [
    "fuchsia/lkg",
    "fuchsia/status_check",
]


def RunSteps(api):
    gitiles_ref = "refs/heads/foo"
    api.lkg.revision(
        "get lkgr",
        builders=[
            "fuchsia/global.ci/core.x64-debug",
            "fuchsia/global.ci/core.x64-release",
        ],
        gitiles_ref=gitiles_ref,
        test_data="foobar",
    )
    api.lkg.build(
        "get lkgb",
        builder="fuchsia/global.ci/core.x64-release",
        gitiles_ref=gitiles_ref,
        test_data="123456",
    )


def GenTests(api):
    yield api.status_check.test("basic")
