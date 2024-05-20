# Copyright 2024 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/roller_configurator",
    "recipe_engine/buildbucket",
]


def RunSteps(api):
    api.roller_configurator.validate()
    api.roller_configurator.resolve(".")

    api.roller_configurator.validate("/fuchsia")
    api.roller_configurator.resolve(".", "/fuchsia")


def GenTests(api):
    yield api.test("basic") + api.buildbucket.ci_build(
        project="fuchsia", git_repo="https://fuchsia.googlesource.com/fuchsia"
    )
