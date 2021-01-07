# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# Must keep this file or else recipe engine complains that StatusApi has no
# test coverage.

DEPS = [
    "fuchsia/state",
    "fuchsia/status_check",
]


def RunSteps(api):
    state = api.state.fetch()
    api.state.save(state)


def GenTests(api):
    yield api.status_check.test("basic") + api.state({"foo": "bar"})
