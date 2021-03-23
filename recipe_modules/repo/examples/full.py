# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

DEPS = [
    "fuchsia/checkout",
    "fuchsia/repo",
    "recipe_engine/path",
]


def RunSteps(api):
    api.repo.checkout_from_build_input(
        remote="https://fuchsia.googlesource.com/manifest", path=api.path["start_dir"],
    )


def GenTests(api):
    yield api.checkout.test("cq", tryjob=True)
    yield api.checkout.test("ci", tryjob=False, properties={"project": "manifest"})
