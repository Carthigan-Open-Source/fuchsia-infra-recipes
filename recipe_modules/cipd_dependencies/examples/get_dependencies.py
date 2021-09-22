# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/cipd_dependencies",
    "fuchsia/status_check",
]


def RunSteps(api):
    """Tests for get_dependencies."""
    api.cipd_dependencies.get_dependencies(
        "read deps", "abc/cdf", "id_abc", "abc/versions.json"
    )


def GenTests(api):
    yield api.status_check.test("default")
