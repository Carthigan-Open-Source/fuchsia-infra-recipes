# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/issuetracker",
]


def RunSteps(api):
    api.issuetracker.file_bug(
        "file bug",
        "Bug title",
        "A detailed description",
        12345,
    )


def GenTests(api):
    yield api.test("basic")
