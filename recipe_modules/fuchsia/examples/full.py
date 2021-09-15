# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.infra.fuchsia import Fuchsia

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/fuchsia",
]


def RunSteps(api):
    api.fuchsia.setup(Fuchsia())


def GenTests(api):
    yield api.buildbucket_util.test("default")
