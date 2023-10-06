# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/recipe_wrapper",
]


def RunSteps(api):  # pylint: disable=invalid-name
    api.recipe_wrapper.deferred_steps_dir


def GenTests(api):  # pylint: disable=invalid-name
    yield (
        api.test("example") + api.recipe_wrapper.properties(deferred_steps_dir="blah")
    )
