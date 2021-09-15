# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# Must keep this file or else recipe engine complains that StatusApi has no
# test coverage.

DEPS = [
    "fuchsia/builder_state",
    "fuchsia/status_check",
]

PYTHON_VERSION_COMPATIBILITY = "PY2+3"


def RunSteps(api):
    state = api.builder_state.fetch_previous_state()
    api.builder_state.save(state)


def GenTests(api):
    yield api.status_check.test("basic") + api.builder_state({"foo": "bar"})
