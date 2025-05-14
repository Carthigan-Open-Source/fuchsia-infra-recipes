# Copyright 2016 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

DEPS = [
    "fuchsia/go",
    "recipe_engine/platform",
]


def RunSteps(api):
    api.go.build(["./..."])
    api.go.test(["./..."])
    api.go.list(["-f", "{{ .ImportPath }}"])
    api.go.install(["./..."])


def GenTests(api):
    yield api.test("basic") + api.platform("linux", 64)
