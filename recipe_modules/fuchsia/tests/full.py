# Copyright 2017 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from PB.recipes.fuchsia.fuchsia.spec import Fuchsia

DEPS = [
    "fuchsia/buildbucket_util",
    "fuchsia/fuchsia",
]


def RunSteps(api):
    api.fuchsia.setup(Fuchsia())


def GenTests(api):
    yield api.buildbucket_util.test("default")
