# Copyright 2019 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

PYTHON_VERSION_COMPATIBILITY = "PY2+3"

DEPS = [
    "fuchsia/experimental",
    "fuchsia/status_check",
    "recipe_engine/properties",
]


def RunSteps(api):
    # Test that the opposite of whatever default is set in __init__.py is negated
    # for every experimental property, to prove the setter works.
    assert api.experimental.resultstore
    assert api.experimental.partial_checkout
    assert api.experimental.test_on_gce
    assert api.experimental.use_old_symbolizer


def GenTests(api):
    yield api.status_check.test("basic") + api.properties(
        **dict(
            {
                "experimental.resultstore": True,
                "experimental.partial_checkout": True,
                "experimental.test_on_gce": True,
                "experimental.use_old_symbolizer": True,
            }
        )
    )
