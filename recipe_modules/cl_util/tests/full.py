# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/cl_util",
]


def RunSteps(api):
    api.cl_util.get_postsubmit_tryjobs(
        change_id="704503",
        host="fuchsia-review.googlesource.com",
        project="infra/infra",
        trigger_all_presubmit=True,
    )


def GenTests(api):
    yield api.test("basic")
