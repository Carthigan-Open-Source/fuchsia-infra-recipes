# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/nullcontext",
    "fuchsia/status_check",
]


def RunSteps(api):
    with api.nullcontext():
        return


def GenTests(api):
    yield api.status_check.test("default")
