# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/ninja",
    "fuchsia/status_check",
]


def RunSteps(api):
    api.ninja("run ninja", [])


def GenTests(api):
    yield api.status_check.test("basic")

    yield api.status_check.test("fail", status="failure") + api.step_data(
        "run ninja", retcode=1
    )
