# Copyright 2022 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/cipd_resolver",
]


def RunSteps(api):
    api.cipd_resolver.resolve_common_tags(
        ref="latest",
        tag_name="git_revision",
        packages=["foo", "bar"],
        packages_requiring_ref=["foo"],
    )


def GenTests(api):
    yield api.test("basic")
